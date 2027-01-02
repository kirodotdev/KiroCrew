"""Run controls on a spawned run, and the fence that keeps them with their session.

``_spawn_scope_refusal`` admits an internal caller only to the runs its own
session started; the queued-spawn lookups answer for a run the gate accepted but
has not started; and the routes steer, release, report lost, mark collected,
retry, delete and stop-all.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import TYPE_CHECKING, Any, cast

from aiohttp import web

from kiro_crew.credential_cut import cut_head

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.messaging import (
        _COLLECTED_ID_MAX_LEN,
        _COLLECTED_IDS_CAP,
        _IDENTITY_LESS_RUN_CONTROL,
        DISMISSAL_FAILED,
        DISMISSAL_LOG_ABSENT,
        DISMISSAL_LOG_COMMITTED,
        DISMISSAL_LOG_FAILED,
        DISMISSAL_NO_FOLDER,
        NATIVE_CHILD_NOT_RESUMABLE,
        SUBAGENT_COMPLETION_KIND,
        SUBAGENT_COMPLETION_META_KEY,
        SUCCESSOR_UNKNOWN,
        DashboardState,
        QueuedReadUnavailable,
        QueuedRun,
        QueuedRunListing,
        _continue_on_loop,
        _record_isolation_denial,
        _redact,
        _run_belongs_to_caller,
        _sel,
        _spawn_on_loop,
        _stopped_before_start,
        app_token_refusal,
        body_int,
        body_not_object_error,
        dashboard_slot_key,
        effective_session_key,
        internal_memory_scope,
        ledger_of,
        logger,
        read_state,
        record_panel_dismissal_outcome,
        spawn_parent_claim,
        subagent_event_slot,
        warm_project_agents_for_spawn,
    )


async def _queued_run(state: DashboardState, run_id: str) -> QueuedRun | None:
    """The accepted spawn *run_id* when it has no run yet, else None.

    A spawn the gate deferred, or one waiting for a slot, exists only as a queue
    entry or a task-store row, so the registry and the run folders cannot name
    it. Without this read a caller that was just told "queued" is then told the
    run does not exist. A read that fails answers None, which leaves the caller
    where it was before this lookup existed.
    """
    if state.subagents is None:
        return None
    try:
        return await state.subagents.queued_run_async(run_id)
    except QueuedReadUnavailable:
        raise  # "not queued" is unknowable: the caller answers 503, never 404
    except Exception:
        logger.debug("Queued-run lookup failed for %s", run_id, exc_info=True)
        return None


def _queue_unreadable() -> web.Response:
    """503 for a lookup the task store could not answer: transient, retry it."""
    return web.json_response(
        {"error": "the task queue is unreadable; retry shortly", "code": "taskq_unavailable"},
        status=503,
        headers={"Retry-After": "2"},
    )


async def _queued_runs(
    state: DashboardState, parent: str | None, *, app: str | None = None
) -> QueuedRunListing:
    """:func:`_queued_run` for a listing: *parent*'s queued spawns (None = all).

    A failed read is a PARTIAL listing, never an empty one: an empty answer
    reads as "nothing queued", the reading that gets accepted work dispatched
    twice.
    """
    if state.subagents is None:
        return QueuedRunListing(())
    try:
        return await state.subagents.queued_runs_async(parent, app=app)
    except Exception:
        logger.debug("Queued-run listing failed", exc_info=True)
        return QueuedRunListing((), partial=True)


async def _queued_lookup(
    request: web.Request, state: DashboardState, run_id: str
) -> QueuedRun | None:
    """The guard's queued lookup for this request, or a fresh one."""
    if "spawn_queued_lookup" in request:
        return cast("QueuedRun | None", request["spawn_queued_lookup"])
    return await _queued_run(state, run_id)  # QueuedReadUnavailable: the caller's 503


def _queued_not_started() -> web.Response:
    """409 for a control that needs a run, aimed at a spawn still queued.

    The same id answers ``queued`` on ``GET /api/spawn/{id}``, so "not found"
    here would contradict it.
    """
    return web.json_response(
        {"error": "queued — not started", "code": "queued_not_started"}, status=409
    )


def _queued_run_payload(queued: QueuedRun) -> dict[str, object]:
    """The wire shape of a queued spawn, shared by the status and list routes.

    ``done: false`` with ``queued: true`` and no transcript: the run has not
    started, so there are no turns and no partial text. ``reason`` and
    ``reason_detail`` are present only when known, the same fields the accept
    answer (``POST /api/spawn``) carries for a deferred spawn.
    """
    data: dict[str, object] = {
        "id": queued.id,
        "task": _redact(queued.task),
        "done": False,
        # Both spellings: ``status`` matches the accept answer
        # (``POST /api/spawn``), ``queued`` is what the poll loops read.
        "status": "queued",
        "queued": True,
        "agent": _redact(queued.agent),
    }
    if queued.accepted_at > 0:
        data["started"] = queued.accepted_at
        data["elapsed"] = max(0, round(time.time() - queued.accepted_at))
    if queued.reason:
        data["reason"] = queued.reason
    if queued.reason_detail:
        data["reason_detail"] = _redact(queued.reason_detail)
    if queued.resuming:
        # It STARTED and waits to go on (after a restart, or to retry): queued,
        # but never "not started".
        data["resuming"] = True
        data["resuming_reason"] = queued.resuming
    return data


def _app_token_caller(request: web.Request) -> str:
    """The app an app-token request acts for, else ``""``.

    ``""`` for the dashboard owner (an empty claim) and for an internal caller,
    whose reach is its own session's (:func:`_spawn_scope_refusal`). An app token
    is neither: it is not the owner, and it presents no session of its own.
    """
    if request.get("internal_auth") is True:
        return ""
    app = request.get("app")
    return app if isinstance(app, str) else ""


def _app_token_parent_refusal(
    request: web.Request, parent_session: str, operation: str
) -> web.Response | None:
    """The answer for an app token naming a parent session that is not its own.

    A run reports into its parent session and takes that session's trust, so an
    app token names only a session the app owns, resolved in that key's namespace
    (``token_auth_callers.app_owner_of_session_key``). No parent at all is allowed,
    as the App Kit SDK starts its runs. The body is the one an internal caller
    gets for a session it cannot vouch for.
    """
    app = _app_token_caller(request)
    if not app or not parent_session:
        return None
    from kiro_crew.dashboard.token_auth_callers import app_owner_of_session_key

    state = request.app["state"]
    owner = app_owner_of_session_key(
        getattr(state, "_slots", None),
        parent_session,
        getattr(getattr(state, "crons", None), "_jobs", None),
        getattr(getattr(state, "subagents", None), "_agents", None),
    )
    if owner == app:
        return None
    _record_isolation_denial(
        app, operation, "parent_session", "the parent session is not the app's"
    )
    return web.json_response(
        {
            "error": "The execution identity is unavailable; Global memory was not used.",
            "code": "member_identity_unavailable",
        },
        status=409,
    )


def _app_token_batch_refusal(
    request: web.Request,
    parent_session: str,
    *,
    batch_id: str = "",
    ids: list[Any] | None = None,
    allow_new_batch: bool = False,
    operation: str = "spawn.batch",
) -> web.Response | None:
    """An app joins or reconciles only a wave the gate admitted under its app and parent.

    A batch is judged by the owner the gate recorded when it counted each of
    the wave's submissions (``_batch_owner``), not by the members the registry
    still holds: a queued member has no run yet, and a refused or evicted one
    never will. The owner's batch, another app's, one whose members disagree,
    and one the gate never counted are refused; a batch nobody has used yet is
    the app's to start when the caller may start one (``allow_new_batch``).
    """
    app = _app_token_caller(request)
    if not app:
        return None
    mgr = request.app["state"].subagents
    runs: list[Any]
    if batch_id and mgr is not None:
        owners = getattr(mgr, "_batch_owner", None)
        owner = owners.get(batch_id) if isinstance(owners, dict) else None
        if owner == (app, parent_session):
            return None
        if (
            allow_new_batch
            and owner is None
            and batch_id not in mgr._batch_submitted
            and not any(run.batch_id == batch_id for run in mgr.all_agents)
        ):
            return None
        runs = []
    else:
        runs = [
            mgr.get(aid) if mgr is not None and isinstance(aid, str) else None
            for aid in (ids or [])
        ]
    if runs and all(
        getattr(run, "app", None) == app
        and getattr(run, "parent_session_key", None) == parent_session
        for run in runs
    ):
        return None
    _record_isolation_denial(
        app, operation, "batch_members", "the batch members are not verifiably the app's"
    )
    return web.json_response(
        {
            "error": "The execution identity is unavailable; Global memory was not used.",
            "code": "member_identity_unavailable",
        },
        status=409,
    )


async def _spawn_scope_refusal(
    request: web.Request, *, claimed_session: str | None = None
) -> web.Response | None:
    """Keep run controls with their originating session, regardless of target member.

    Every INTERNAL caller (kiro-cli's MCP servers, the CLI) takes the ownership
    check, whatever memory store its identity resolved to and whether it resolved
    one at all: a verified Global-memory session is still only the owner of its
    own runs, and a caller that presented no ``X-Session-Key`` owns no run a
    session started. Only the dashboard owner (cookie auth, no ``internal_auth``,
    no app claim) is admitted without it, because that surface IS the owner. An
    app token is not the owner: it reaches only a run recorded under its own app
    (the run's ``app``, as the listing bounds it), whatever session started it.
    Refusals answer 404 ``task_scope_denied`` so a run id is never confirmed to a
    caller that may not see it; the identity-less refusal says why, since a wrong
    run id and a missing identity are indistinguishable from the caller's side
    otherwise.
    """
    scope, refusal = await internal_memory_scope(
        request, "spawn.access", claimed_session=claimed_session
    )
    if refusal is not None:
        return refusal
    app_token = _app_token_caller(request)
    if request.get("internal_auth") is not True and not app_token:
        # The dashboard surface is the owner's, or a teammate's: another dashboard
        # session holds the same empty app claim and is refused here.
        from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

        return await require_owner_for_dashboard_caller(request, "spawn.access")
    caller = request.headers.get("X-Session-Key", "")
    state = request.app["state"]
    run_id = request.match_info["agent_id"]
    info = state.subagents.get(run_id) if state.subagents else None
    queued: QueuedRun | None = None
    if info is None and state.subagents:
        # Kept on the request, None included, so the handler does not ask the
        # store again.
        try:
            queued = request["spawn_queued_lookup"] = await _queued_run(state, run_id)
        except QueuedReadUnavailable:
            return _queue_unreadable()
    parent: object
    # The app the run is recorded under; ``None`` when nothing records one.
    run_app: object = None
    # One order, stated once: the live run, then a spawn the gate is still
    # holding, then the persisted record, then a harness-native card.
    if info is not None:
        parent = info.parent_session_key
        run_app = getattr(info, "app", "")
    elif queued is not None:
        # A spawn the gate is still holding has no run folder yet; its row's
        # session key is the originating session, the field the live branch
        # reads from ``info``.
        parent = queued.parent_session_key
        run_app = queued.app
    elif (record := await asyncio.to_thread(read_state, run_id)) is not None:
        # The persisted record spells the field ``parent_session``
        # (``subagent_persistence.write_state``). A record that lacks it is an
        # unknown owner, not a parentless run: ``None`` stays ``None``.
        parent = record.get("parent_session")
        from kiro_crew.subagent_persistence import _record_app

        run_app = _record_app(record)
    else:
        # A harness-native child has no managed run and no persisted record; its
        # ownership is the dashboard slot that tracks its card. Anything else
        # unknown stays ``None`` and is refused.
        card = (getattr(state, "_native_cards", None) or {}).get(run_id)
        # The card stores the bare slot key (``_register_native_card``); the
        # caller's identity is that slot's session key, ``dashboard:<slot>``.
        slot = card.get("slot") if isinstance(card, dict) else None
        parent = f"dashboard:{slot}" if isinstance(slot, str) and slot else None
    if app_token:
        if isinstance(run_app, str) and run_app == app_token:
            return None
        _record_isolation_denial(
            app_token, "spawn.access", f"run={run_id}", "the run was not started by this app"
        )
        return web.json_response({"error": "not found", "code": "task_scope_denied"}, status=404)
    if _run_belongs_to_caller(caller, run_id, parent):
        return None
    _sel().log_api_access(
        caller=caller or "internal",
        operation="spawn.access",
        outcome="denied",
        source="subagent",
        error=(
            "The run belongs to another originating session."
            if caller
            else "The caller presented no session identity."
        ),
        resources=f"run={run_id} scope={'private' if scope else 'global'}",
    )
    return web.json_response(
        {
            "error": "not found" if caller else _IDENTITY_LESS_RUN_CONTROL,
            "code": "task_scope_denied",
        },
        status=404,
    )


def _native_child_refusal(state: "DashboardState", conversation_id: str) -> str | None:
    """Typed reason when *conversation_id* is a harness-native child of a live
    session (kiro-cli ``use_subagent`` / KAS subtask / Claude Agent tool), else None."""
    probe = getattr(state.subagents, "native_child_resume_refusal", None)
    if not callable(probe):
        return None
    try:
        reason = probe(conversation_id)
    except Exception:  # noqa: BLE001 - advisory lookup
        return None
    # A typed refusal is a str with the known prefix; anything else (a test
    # double's attribute, a stray object) is not a refusal.
    if isinstance(reason, str) and reason.startswith(NATIVE_CHILD_NOT_RESUMABLE):
        return reason
    return None


async def api_spawn_steer(request: web.Request) -> web.Response:
    """POST /api/spawn/{agent_id}/steer — inject into a RUNNING run's turn.

    Body: ``{message, mode?}``. ``mode="interrupt"`` (default) injects into
    the running turn; ``mode="follow_up"`` queues the message for delivery as
    a continuation AFTER the run's current turn completes (never interrupts).
    """
    state: DashboardState = request.app["state"]
    if not state.subagents:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"},
            status=503,
        )
    agent_id = request.match_info["agent_id"]
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard import answering_mode, approve_for_me, deny_override
    from kiro_crew.dashboard.handlers._shared import _run_of_key
    from kiro_crew.messaging import owner_grants

    # The caller's authority, read before the handler awaits anything, as the spawn route
    # reads it. The run it applies to is read once it is admitted, below.
    keeps_following = deny_override.steer_keeps_following(request, state)
    turn_asks = request.get("internal_auth") is True
    turn_holds = approve_for_me.asking_turn_holds(request, state)
    arrived_askers = approve_for_me.asking_agents(request, state)
    from kiro_crew.shared_crew import turn_sender

    # The teammates the run already rests on, and those who ask for this.
    asking = deny_override.asking_senders(request, state)
    withheld = owner_grants.dispatch_withheld(
        state, request.headers.get("X-Session-Key", ""), run_of_key=_run_of_key
    )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    message = str(body.get("message", "") or "").strip()
    if not message:
        return web.json_response(
            {"error": "message is required", "code": "message_required"}, status=400
        )
    mode = str(body.get("mode", "") or "interrupt").strip()
    if mode not in ("interrupt", "follow_up"):
        return web.json_response(
            {"error": "mode must be 'interrupt' or 'follow_up'", "code": "invalid_mode"},
            status=400,
        )
    run = state.subagents.get(agent_id) if withheld else None
    if run is not None and not run.done:
        # The run, and every follow-up and run under it, loses the owner's grants. A
        # seeded run's state.json takes the mark before the live run does, so a steer
        # accepted below is one a restart's resume keeps marked; a mark not saved
        # delivers nothing. A run not seeded yet (a start waiting on approval) is marked
        # live only: the session record that makes it resumable is written with the mark.
        # A finished run is skipped: the steer below refuses it, and its record may be
        # gone, which would turn that refusal into a retry.
        unseeded = getattr(run, "_folder_seeded", False) is not True
        try:
            saved = unseeded or await state.subagents._write_state_off_loop(
                run, "owner grants", owner_grants_withheld=True
            )
        except Exception:  # noqa: BLE001 - refused below as retryable
            logger.warning("owner-grants mark of %s could not be saved", agent_id, exc_info=True)
            saved = False
        if not saved:
            return web.json_response(
                {
                    "error": "the run's record could not be saved, so nothing was delivered; "
                    "retry shortly",
                    "code": "owner_grants_unsaved",
                },
                status=503,
                headers={"Retry-After": "5"},
            )
        owner_grants.withhold_run(run)
    # Noted before the text may reach the run: what comes through a restart from that
    # chat then asks (``deny_override.continuation_senders_known``). Only a live run takes
    # text; a missing or finished one is refused below as it is, noting nobody.
    target = state.subagents.get(agent_id)
    if target is not None and not target.done:
        not_noted = await deny_override.note_or_refusal(state, request, agent_id, arrived=asking)
        if not_noted is not None:
            return not_noted
        if state.subagents.get(agent_id) is not target:
            # The note is of the run read above: text for another one under this id would
            # reach it unnoted.
            return web.json_response(
                {"error": "the run changed while the steer waited", "code": "run_changed"},
                status=409,
            )
    # Bound to the live run noted above (``None``: nothing takes the text, refused below).
    steered = (getattr(state.subagents, "_agents", None) or {}).get(agent_id)
    if steered is not target:
        steered = None
    if steered is not None and not turn_asks:
        # A person writes to a sub-agent of a routine: the same as writing into its chat.
        run_mode.take_back(answering_mode.followed_session(steered, state) or "")
    # A turn's ask follows as the turn does; the owner's keeps what the run has
    # (``deny_override.asked_work_follows``).
    followup_follows = keeps_following and (turn_asks or answering_mode.run_follows(steered))
    if mode == "follow_up":
        # A person's follows as the run does when it is sent: a steer may end that first.
        afm = turn_holds if turn_asks else None
        joined = steered if steered is not None and not steered.done and turn_holds else None
        if joined is not None:
            askers = joined._approve_for_me_askers
            now = joined._approve_for_me_askers = approve_for_me.with_askers(askers, arrived_askers)
        # Only the asker's: the dispatch adds whoever the run rests on by then
        # (``turn_sender.of_follow_ups``), so a steer refused meanwhile adds nobody.
        with deny_override.spawn_mode(state, followup_follows, asking, approve_for_me=afm):
            ok, detail = await state.subagents.follow_up_run(agent_id, message)
        if joined is not None and not ok and joined._approve_for_me_askers is now:
            joined._approve_for_me_askers = askers  # nobody asked for anything
    else:
        token = None
        if steered is not None:
            # Whoever asks directs the run from here on, as soon as the text may reach
            # it: it follows the chat's mode only while each teammate is admitted, and
            # not at all for an asker who does not keep it.
            token = turn_sender.run_steered(steered, asking, stops_following=not keeps_following)
        late = getattr(steered, "_late_approvals", None) if not keeps_following else None
        on_afm = steered if getattr(steered, "_approve_for_me", False) is True else None
        if not turn_asks:
            on_afm = None

        def _redirected() -> None:
            # Right before the text is handed over: a refusal before that leaves the run,
            # and its yeses, as they were. A steer that does not keep authority ends every
            # earlier yes to a call the run asked for. One from a turn the chat's
            # approve-for-me does not answer ends that mode for the run, and another one's
            # agents count as the run's askers do.
            if late is not None:
                late.note_redirected()
            if on_afm is not None:
                # A steer that waited gives no mode back that another one took meanwhile.
                on_afm._approve_for_me = on_afm._approve_for_me and turn_holds
                on_afm._approve_for_me_askers = approve_for_me.with_askers(
                    on_afm._approve_for_me_askers, arrived_askers
                )

        try:
            ok, detail = await (
                state.subagents.steer_run(agent_id, message, before_delivery=_redirected)
                if late is not None or on_afm is not None
                else state.subagents.steer_run(agent_id, message)
            )
        except BaseException:
            if token is not None:
                turn_sender.run_steer_settled(steered, token)  # may have reached it
            raise
        if token is not None and not ok and detail.startswith(turn_sender.RUN_STEER_NOT_DELIVERED):
            # Refused before the run saw any of it: it changes nothing. A provider that
            # raised or answered no may still have it, so that steer stands.
            # shortcut: the chat's list keeps the teammate, so after a restart its
            # continuations ask; upgrade only if that question proves common.
            turn_sender.run_steer_refused(steered, token)
        elif token is not None:
            turn_sender.run_steer_settled(steered, token)
    if not ok:
        if detail == "not_found":
            native = _native_child_refusal(state, agent_id)
            if native is not None:
                return web.json_response(
                    {"error": native, "code": NATIVE_CHILD_NOT_RESUMABLE}, status=409
                )
            try:
                if await _queued_lookup(request, state, agent_id) is not None:
                    return _queued_not_started()
            except QueuedReadUnavailable:
                return _queue_unreadable()
            return web.json_response({"error": detail, "code": "not_found"}, status=404)
        if detail.startswith("not_running"):
            return web.json_response({"error": detail, "code": "not_running"}, status=409)
        if detail.startswith("session_starting"):
            # Transient: the run is alive but its session has not registered
            # yet. 503 + Retry-After tells clients to retry, unlike
            # the terminal 502 steer_failed.
            return web.json_response(
                {"error": detail, "code": "session_starting"},
                status=503,
                headers={"Retry-After": "5"},
            )
        return web.json_response({"error": detail, "code": "steer_failed"}, status=502)
    return web.json_response(
        {"id": agent_id, "status": "follow_up_queued" if mode == "follow_up" else "steered"}
    )


async def api_spawn_release(request: web.Request) -> web.Response:
    """POST /api/spawn/{agent_id}/release — end a continuable conversation.

    Deletes the persisted session mapping and the on-disk session files. A
    backend that owns its own session store answers ``not_disposed``: Crew
    forgot the conversation, but nothing deleted that backend's session.
    Refuses while a run is in flight on the conversation.

    A spawn that was accepted and has not started is cancelled instead: it
    never starts, and the answer says ``cancelled``. That is the one control a
    parent has over a run the gate is still holding, which otherwise keeps the
    parent attached until it starts on its own. A run that is resuming already
    started, so it takes the release path like any run in flight.
    """
    state: DashboardState = request.app["state"]
    if not state.subagents:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"},
            status=503,
        )
    conv_id = request.match_info["agent_id"]
    if state.subagents.get(conv_id) is None:
        try:
            queued = await _queued_lookup(request, state, conv_id)
        except QueuedReadUnavailable:
            return _queue_unreadable()
        if queued is not None and not queued.resuming:
            cancelled = await state.subagents.cancel_queued(
                conv_id,
                queued.parent_session_key,
                stop_origin="cancelled by its parent session",
            )
            if cancelled:
                return web.json_response({"conversation": conv_id, "status": "cancelled"})
            # It started (or another stop ended it) between the read and the
            # cancel: the release below answers for whatever it is now.
    ok, detail = await state.subagents.release_conversation_async(conv_id)
    if not ok:
        if detail.startswith("conversation_busy"):
            return web.json_response({"error": detail, "code": "conversation_busy"}, status=409)
        return web.json_response({"error": detail, "code": "conversation_gone"}, status=404)
    if detail.startswith("not_disposed"):
        # Crew forgot it, but the backend's own session store still holds it,
        # so a later continue may resume it: the status says exactly that.
        return web.json_response(
            {"conversation": conv_id, "status": "not_disposed", "detail": detail}
        )
    return web.json_response({"conversation": conv_id, "status": "released"})


async def api_spawn_lost(request: web.Request) -> web.Response:
    """POST /api/spawn/lost — reconcile a batch member whose spawn POST failed.

    Called by ``spawn_run`` (mcp_core) when a member was explicitly rejected
    BEFORE ``mgr.spawn`` ran (validation 400 / 503), so the response carried
    no ``counted`` flag. Every sibling's ``batch_total`` already counts the
    lost member, so without this reconcile the wave's ``submitted < expected``
    forever and held digest results strand until restart (Opus MEDIUM + Design
    Review CONCERN 1).

    Transport failures are excluded because the gateway may have accepted the
    member before its response failed; reconciling that member as lost could
    close the wave early. The stuck-wave sweep safely handles truly lost
    transport submissions after its grace period.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "spawn.lost")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.subagents:
        return web.json_response({"error": "subagents not available"}, status=503)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    batch_id = str(body.get("batch_id", "") or "")[:32]
    if not batch_id or not batch_id.isalnum():
        return web.json_response({"error": "valid batch_id required"}, status=400)
    try:
        batch_total = max(0, min(body_int(body.get("batch_total", 0) or 0), 1000))
    except (TypeError, ValueError):
        batch_total = 0
    reason = cut_head(str(body.get("reason", "") or "spawn submission failed"), 300)
    parent_session = str(body.get("parent_session", "") or "")
    _, refusal = await internal_memory_scope(
        request, "spawn.batch", claimed_session=spawn_parent_claim(request, parent_session)
    )
    if refusal is None:
        refusal = _app_token_parent_refusal(request, parent_session, "spawn.batch")
    if refusal is None:
        refusal = _app_token_batch_refusal(request, parent_session, batch_id=batch_id)
    if refusal is not None:
        return refusal
    from kiro_crew.dashboard.card_send import card_turn_seen

    # A card turn seen when this request arrived, even if stopped during the awaits.
    if parent_session and card_turn_seen(request, parent_session):
        return web.json_response({"status": "ignored_card_turn", "batch_id": batch_id})
    state.subagents.record_lost_submission(
        batch_id, batch_total, reason, parent_session_key=parent_session
    )
    return web.json_response({"status": "reconciled", "batch_id": batch_id})


async def api_spawn_mark_collected(request: web.Request) -> web.Response:
    """POST /api/spawn/mark-collected — suppress injection for blocking tool.

    Called by the spawn_sub_agents MCP tool once the reply frame carrying these
    results was written to its parent's pipe (``on_answered``, never before the
    write), with ``ids`` and ``written: true``, or, from a pooled backend, once it
    was written into the MCP broker (``on_relayed``), with ``relayed_ids`` and the
    ``digest`` of the text written. Only such a mark
    flags each named child of the claimed parent ``_collected_inline``, the mark
    every completion route reads, so the subsequent _subagent_done callback skips
    the _run_chat injection (the model already processed these results as a
    tool-call return value). Without this, each completion event triggers a
    redundant LLM turn whose response shadows any [OPTIONS:] buttons the
    synthesis message rendered.

    Every parent's mark is pending until the turn that received it releases
    (``kiro_crew.parent_turns``), and only a landed release settles its children
    on a tab that shows the parent (``_settle_inline``, through
    :func:`_settle_collected_on_slot`).
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "spawn.mark_collected")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    from kiro_crew.spawn_call_receipts import valid_digest

    # A relayed mark names its children apart from ``ids``, so a gateway that
    # honours any ``ids`` mark refuses it rather than taking it as delivered.
    relayed_ids = body.get("relayed_ids")
    ids = body.get("ids") if relayed_ids is None else relayed_ids
    if not ids or not isinstance(ids, list):
        return web.json_response(
            {"error": "'ids' array required", "code": "ids_required"}, status=400
        )
    relay = body.get("digest") if relayed_ids is not None else None
    if relayed_ids is not None and not valid_digest(relay):
        return web.json_response(
            {"error": "a relayed mark needs a valid digest", "code": "invalid_relayed_mark"},
            status=400,
        )
    parent_session = str(body.get("parent_session", "") or "")
    _, refusal = await internal_memory_scope(
        request, "spawn.batch", claimed_session=spawn_parent_claim(request, parent_session)
    )
    if refusal is None:
        refusal = _app_token_parent_refusal(request, parent_session, "spawn.batch")
    if refusal is None:
        refusal = _app_token_batch_refusal(request, parent_session, ids=ids)
    if refusal is not None:
        return refusal
    # Only a mark sent after its reply frame was written changes anything, or a
    # relayed one: a caller that says neither (a kirocrew-core from before this
    # mark moved behind the write) may have marked a reply the parent never received.
    if isinstance(relay, str):
        _flag_collected_inline(state, ids, parent_session, relay=relay)
    elif body.get("written") is True:
        _flag_collected_inline(state, ids, parent_session)
    slot_name = dashboard_slot_key(parent_session)
    if not slot_name or not state.get_slot(slot_name):
        return web.json_response({"status": "no_slot"})
    return web.json_response({"status": "ok", "marked": len(ids)})


def _settle_collected_on_slot(slot: Any, ids: set[str], subagents: Any = None) -> list[Any]:
    """Settle on *slot* the children in *ids* its parent holds inline, and return
    the delivery marks the caller owes for them.

    A child whose completion is already QUEUED on the slot (its delivery timed out
    waiting on the turn that returned it) is settled here: the queued announce is
    removed so it never plays as a redundant turn, and its owed delivery marks are
    returned to be written now, since the tool's return value IS the consumption.
    Its id is kept out of ``_subagents_inline_collected``, where nothing would ever
    discard it again; the rest go on it (bounded to ``_COLLECTED_IDS_CAP``) for the
    tab route to discard as each completion is skipped. Only *ids* count -- the
    tab's own children, marked after the reply carrying them was written -- so any
    other queued completion still plays as a turn: a duplicate at worst, never a
    loss.
    """
    from kiro_crew.dashboard import stop_report_hold

    wanted = set(ids)
    owed: list[Any] = []
    # A completion a person's Stop set aside (``stop_report_hold``) counts as queued.
    held = list(getattr(slot, "_held_reports", None) or [])
    for item in list(slot._queue) + held:
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        card = meta.get(SUBAGENT_COMPLETION_META_KEY) if meta else None
        aid = card.get("agentId") if isinstance(card, dict) and card.get("kind") == "single" else ""
        if item.get("kind") != SUBAGENT_COMPLETION_KIND or aid not in wanted:
            continue
        queue_id = str(item.get("id") or "")
        if slot.queue_remove_by_id(queue_id) is None and not (
            item in held and stop_report_hold.remove(slot, queue_id)
        ):
            continue
        wanted.discard(aid)
        try:
            owed.extend(slot.take_pending_subagent_deliveries([str(item.get("content") or "")]))
        except Exception:
            logger.debug("Could not claim delivery marks for %s", aid, exc_info=True)
    if subagents is not None:
        # A completion still queued was settled above. One already handed to
        # the parent and not queued (injected, or settled by an earlier
        # release) has passed every check that would discard its id, so it
        # stays out of the set.
        wanted = {
            aid
            for aid in wanted
            if getattr(subagents.get(aid), "_reported_to_parent", False) is not True
        }
    room = max(0, _COLLECTED_IDS_CAP - len(slot._subagents_inline_collected))
    slot._subagents_inline_collected.update(sorted(wanted)[:room])
    return owed


def _flag_collected_inline(
    state: DashboardState,
    ids: list[Any],
    parent_session: str,
    *,
    relay: str | None = None,
) -> set[str]:
    """Flag the claimed parent's OWN named children as delivered inline, and
    return the ids flagged.

    Only a child whose ``parent_session_key`` is the authorised claim is flagged:
    an unknown id, another parent's child and a parentless claim mark nothing,
    so no caller can suppress a completion owed to a parent it is not. Bounded
    like the slot set: the first 200 ids, each at most ``_COLLECTED_ID_MAX_LEN``.

    Every parent gets only a pending mark (``kiro_crew.parent_turns``): it is held
    under the attempt now holding the parent's permit, and the end of that
    attempt confirms it if the turn landed and revokes it otherwise. It is held
    only when that attempt is the one that spawned the child (``_spawned_under``,
    recorded by ``POST /api/spawn``) and the one that read it done
    (``_seen_done_under``, stamped by ``GET /api/spawn/{id}``): a mark processed
    after its attempt ended, while no turn or a later attempt holds the permit (an
    in-claim retry, the same task's next turn, another turn, an injection or a
    compaction), flags nothing, so the completion is delivered. A ``relay`` (the
    reply's digest) holds them as relayed marks (``_inline_relay``: the parent's ACP
    session and that digest), which that attempt's landed release confirms only
    with kiro-cli's report of that reply in that session (``_settle_inline``).
    """
    flagged: set[str] = set()
    mgr = state.subagents
    if mgr is None or not parent_session:
        return flagged
    ledger = ledger_of(state.sessions)
    if ledger is None:
        return flagged
    token = state.sessions.turn_token(parent_session, open_attempt=False)
    if token is None:
        return flagged
    held_relay: tuple[str, str] | None = None
    if relay is not None:
        from kiro_crew.agent_sdk.capabilities import capabilities_of

        # Only a harness whose stream reports the call a relayed mark needs, and
        # only in the parent's own ACP session; on any other session, holding it
        # would only delay the completion.
        provider = getattr(state.sessions, "get_provider", lambda _key: None)(parent_session)
        scope = getattr(provider, "session_id", "")
        from kiro_crew.edition_locks import runtime_fabric_on

        if runtime_fabric_on():
            # Every chat's kirocrew-core is a shared stub: more harnesses are read.
            from kiro_crew.spawn_receipts_fabric import reports_replies

            if not reports_replies(provider, scope):
                return flagged
        elif (
            capabilities_of(provider).reports_spawn_call_receipts is not True
            or not isinstance(scope, str)
            or not scope
        ):
            return flagged
        held_relay = (scope, relay)
    foreign = 0
    for aid in ids[:200]:
        if not isinstance(aid, str) or not 0 < len(aid) <= _COLLECTED_ID_MAX_LEN:
            continue
        record = mgr.get(aid)
        if record is None:
            continue
        if getattr(record, "parent_session_key", None) != parent_session:
            foreign += 1
            continue
        if (
            getattr(record, "_seen_done_under", None) != token
            or getattr(record, "_spawned_under", None) != token
        ):
            # The attempt that spawned this child, or the one that read it done,
            # is not the one holding the permit now: that attempt ended and the
            # reply reached no live turn.
            continue
        # A written mark already held under this attempt is evidence enough: a
        # relayed one for the same child does not replace it.
        written_here = (
            getattr(record, "_inline_state", "") == "pending"
            and getattr(record, "_inline_token", None) == token
            and getattr(record, "_inline_relay", None) is None
        )
        record._inline_relay = None if written_here else held_relay
        record._inline_state = "pending"
        record._inline_token = token
        record._collected_inline = True
        flagged.add(aid)
    ledger.hold_marks(token, sorted(flagged))
    if foreign:
        logger.warning(
            "mark-collected: ignored %d id(s) that are not children of the calling parent",
            foreign,
        )
    return flagged


async def api_spawn_retry(request: web.Request) -> web.Response:
    """POST /api/spawn/{agent_id}/retry — re-spawn a FAILED subagent's task.

    Backs the chip's "Retry failed (N)" batch control. Only terminal failed
    agents are retryable (never running ones — that would double the work —
    and never user-stopped ones — the user killed that work on purpose).
    Spawns a fresh agent with the original task/agent/parent (new id; the old
    terminal card stays for history); a failed follow-up is sent again as a
    follow-up of the conversation it ran in. Batch identity is NOT carried over:
    the retry is a standalone spawn, so a wave's digest accounting (already
    completed) is never reopened. The replacement follows its chat's mode when the
    failed run did and the caller leaves it so (``deny_override.steer_keeps_following``).
    """
    from kiro_crew.dashboard import answering_mode, approve_for_me, deny_override

    state: DashboardState = request.app["state"]
    # Read before the handler awaits anything, as the spawn route reads it.
    keeps_following = deny_override.steer_keeps_following(request, state)
    turn_asks = request.get("internal_auth") is True
    turn_holds = approve_for_me.asking_turn_holds(request, state)
    arrived_askers = approve_for_me.asking_agents(request, state)
    retry_asking = deny_override.asking_senders(request, state)
    if not state.subagents:
        return web.json_response({"error": "subagents not available"}, status=503)
    agent_id = request.match_info["agent_id"]
    if agent_id.startswith("native:"):
        return web.json_response(
            {"error": "native subagents run inside the parent turn and cannot be retried"},
            status=400,
        )
    old = state.subagents.get(agent_id)
    if not old:
        try:
            if await _queued_lookup(request, state, agent_id) is not None:
                return _queued_not_started()
        except QueuedReadUnavailable:
            return _queue_unreadable()
        # The pump can register the run while that lookup awaited; the
        # registry then answers, not the folder.
        old = state.subagents.get(agent_id)
    if not old:
        try:
            recorded = await asyncio.to_thread(read_state, agent_id)
        except (OSError, ValueError):
            recorded = None
        if recorded is not None:
            # Its record left memory (a gateway restart, or past the failed-run
            # bound). The folder holds only the redacted task and not the run's
            # approval mode, so a retry from it would run a different
            # experiment: refused, not replayed.
            logger.info("Retry of %s refused: run record not in memory", agent_id)
            return web.json_response(
                {
                    "error": (
                        f"run {agent_id} has no record in memory, so it cannot be "
                        "retried as it ran; use spawn_continue on it, or spawn its "
                        "task again"
                    ),
                    "code": "retry_unavailable",
                },
                status=409,
            )
        return web.json_response({"error": "not found"}, status=404)
    if not old.done:
        return web.json_response({"error": "agent is still running"}, status=409)
    if old.outcome != "failed":
        return web.json_response(
            {"error": f"only failed agents can be retried (outcome={old.outcome})"},
            status=409,
        )
    # Claimed before the first await, on the manager that also guards the
    # continuation side: two retries arriving together (two tabs, a double
    # click) and a retry racing a spawn_continue cannot both start work.
    successor = state.subagents.claim_retry(old)
    if isinstance(successor, str) and successor:
        return web.json_response(
            {
                "error": (
                    f"run {agent_id} was already picked up by run {successor}; "
                    "retrying it would run its task a second time"
                ),
                "code": "retry_superseded",
            },
            status=409,
        )
    # Fair admission (Shared Crew), as for spawn and continue: the retry is a new
    # child run charged to the parent session's initiator.
    from kiro_crew.shared_crew.admission_entry import admit_subagent

    try:
        # The note before the admission: no await sits between admitting the child
        # and handing it to ``_retry_failed_run``, so a cancel cannot leave it charged.
        not_noted = await deny_override.note_or_refusal(
            state, request, agent_id, arrived=retry_asking
        )
        if not_noted is not None:
            return not_noted
        # Inside the claim-settling ``finally``: an admission that raises (an
        # unreadable task store) started nothing, so the claim is released.
        child_admission = await admit_subagent(request, state, old.parent_session_key or "")
        if child_admission.rejected:
            return child_admission.refusal_response()
        if not deny_override.teammate_still_acting(request):
            # Access ended while the admission waited: the child it admitted never starts.
            await child_admission.abandon()
            return deny_override.teammate_access_ended()
        follows = keeps_following and answering_mode.run_follows(old)
        from kiro_crew.shared_crew.turn_sender import merge as merge_senders

        retry_senders = merge_senders(getattr(old, "_spawn_senders", ()), retry_asking)
        # As the failed run did, and only while the mode answers a turn that asks for it.
        afm = getattr(old, "_approve_for_me", False) is True and (turn_holds or not turn_asks)
        askers = approve_for_me.with_askers(
            getattr(old, "_approve_for_me_askers", None), arrived_askers
        )
        with deny_override.spawn_mode(
            state, follows, retry_senders, approve_for_me=afm, askers=askers
        ):
            return await _retry_failed_run(state, agent_id, old, admission=child_admission)
    finally:
        # Releases a claim still pending: every path that started nothing. A
        # landed start was settled with its id, and a spawn that raised with
        # SUCCESSOR_UNKNOWN; this call leaves both alone.
        state.subagents.settle_retry(old, None)


async def _retry_failed_run(
    state: "DashboardState", agent_id: str, old: Any, *, admission: Any = None
) -> web.Response:
    """Start the replacement run for a failed *old*; the checks are the caller's.

    *admission* is the retry's Shared Crew child admission: attached to the
    replacement run when one starts, given back otherwise.
    """
    started: list[tuple[str, str]] = []

    async def _start() -> web.Response:
        assert state.subagents is not None
        execution = old.execution_context
        if execution is None:
            from kiro_crew.subagent_persistence import read_run_execution

            try:
                execution = await asyncio.to_thread(read_run_execution, old.id)
            except (OSError, ValueError) as exc:
                return web.json_response(
                    {"error": f"memory_unavailable: {exc}", "code": "memory_unavailable"},
                    status=400,
                )
        # An isolated run (``spawn_run`` ``isolate``) is retried isolated, from the
        # cwd it was admitted with, never inside the failed run's worktree.
        isolate = str(getattr(old, "isolate", "") or "")
        worktree = getattr(old, "worktree", None)
        retry_cwd = worktree.source_cwd if isolate and worktree is not None else old.cwd
        # A follow-up's task was written for its conversation, so it is retried as a
        # follow-up of the conversation it ran in, starting where one would start.
        from kiro_crew.subagent_persistence import subagent_id_from_conversation_key

        owner = subagent_id_from_conversation_key(str(getattr(old, "conversation_key", "") or ""))
        owner = "" if owner in (None, old.id) else owner
        if owner:
            retry_cwd = await asyncio.to_thread(state.subagents.recorded_cwd, old.id)
        # Same validated warm as the primary spawn handler. That cwd was validated
        # at the ORIGINAL spawn, but the allowlist may have changed since (and a
        # gateway restart leaves the cache cold), so it is re-checked against the
        # current config before any discovery read.
        if old.agent:
            await warm_project_agents_for_spawn(state, retry_cwd or "")
        from kiro_crew.shared_crew.admission_gate import Admission
        from kiro_crew.shared_crew.admission_link import link_spawn

        run_id = "" if admission is None else await link_spawn(admission, state.subagents)
        if run_id is None:
            # Nothing started: the caller's ``finally`` releases the retry claim.
            return Admission(None, "rejected", store_unavailable=True).refusal_response()
        if owner:
            # Every other setting (model, effort, backend, scope, depth) comes from
            # the failed run's own record.
            start = _continue_on_loop(
                state,
                owner,
                old._raw_task or old.task,
                parent_session_key=old.parent_session_key,
                agent=old.agent,
                max_turns=old.max_turns,
                cwd=retry_cwd,
                approval_mode=old.approval_mode or None,
                silent=old.silent,
                _memory_mode=execution.memory_mode,
                _settings_from=old.id,
                **({"_preassigned_id": run_id} if run_id else {}),
            )
        else:
            start = _spawn_on_loop(
                state,
                old._raw_task or old.task,
                parent_session_key=old.parent_session_key,
                agent=old.agent,
                max_turns=old.max_turns,
                cwd=retry_cwd,
                **({"isolate": isolate} if isolate else {}),
                model=old.model or None,
                # Like model and the context groups: a retry must run at the SAME
                # effort as the run it replaces, or it is a different experiment.
                reasoning_effort=old.reasoning_effort,
                # And as the same kind of work: without it the retry loses the
                # owner's pins for that kind's role (``subagent_<kind>`` in
                # ``agent.role_models`` / ``role_efforts``). The follow-up branch
                # above takes it from the record (``_settings_from``).
                **({"task_kind": old.task_kind} if getattr(old, "task_kind", "") else {}),
                # And on the same backend: a retry on the default harness would be a
                # different experiment, and a quiet one.
                backend=getattr(old, "backend", None),
                # And under the same guarantees: a required run (``require``) retried
                # without them would start unchecked and could take a failover hop.
                # The retry's cold start re-checks the harness (``required_harness``).
                **({"require": list(old.require)} if getattr(old, "require", ()) else {}),
                approval_mode=old.approval_mode or None,
                silent=old.silent,
                # A retry must see the SAME context scope as the run it replaces —
                # otherwise the retried agent is a different experiment.
                delegation=dict(old.delegation),
                include_memory=old.include_memory,
                **({"memory_shadow": True} if getattr(old, "memory_shadow", False) else {}),
                include_lessons=old.include_lessons,
                include_project=old.include_project,
                # Same scope the original ran under. Omitting it makes a retry widen to
                # the global store, so the failure mode is "retrying a delegation leaks
                # it" -- and a retry is exactly when nobody re-reads the scope.
                memory_store=old.memory_store,
                crew=old.crew,
                app=execution.app,
                _memory_mode=execution.memory_mode,
                _execution_context=execution.to_record(),
                # The replacement keeps its tree position and root chat's panel even when
                # the parent's record is gone and admission cannot read it.
                _depth=getattr(old, "depth", None),
                _root_session_key=getattr(old, "root_session_key", None),
                # And what a person approved for that backend (``subagent_backend_guards``).
                _guard_consent=getattr(old, "guard_consent", None),
                # And its line class: a retry of a person's own sub-agent is still theirs.
                _person_child=bool(getattr(old, "person_child", False)),
                **({"_preassigned_id": run_id} if run_id else {}),
            )
        import contextlib

        from kiro_crew.shared_crew.admission_entry import admitted_scope

        try:
            with admitted_scope(admission) if admission is not None else contextlib.nullcontext():
                info = await start
        except BaseException:
            # The spawn may have accepted its durable row before it raised (a
            # cancelled request included), so whether a successor exists is unknown:
            # the claim stays taken rather than letting a second retry run the task.
            state.subagents.settle_retry(old, SUCCESSOR_UNKNOWN)
            raise
        if not info:
            return web.json_response(
                {"error": f"capacity reached ({state.subagents.max_concurrent})"}, status=429
            )
        if info.done and info.error:
            return web.json_response({"error": info.error}, status=400)
        # Stopped before it started: nothing ran, so the claim is left pending for
        # the caller's ``finally`` to release and the failed run stays retryable.
        stopped = _stopped_before_start(info)
        if stopped is not None:
            return stopped
        state.subagents.settle_retry(old, info.id)
        logger.info("Subagent %s retried as %s (POST /api/spawn/{id}/retry)", agent_id, info.id)
        started.append((info.id, getattr(info, "conversation_key", "") or f"subagent:{info.id}"))
        return web.json_response({"id": info.id, "retried_from": agent_id, "status": "spawned"})

    try:
        response = await _start()
    except BaseException:
        if admission is not None:
            await admission.abandon()
        raise
    if admission is not None:
        if started:
            run, key = started[0]
            # A follow-up runs on its conversation's key, the one its nested spawns name.
            await admission.attach_child(run, session_key=key, also=(f"subagent:{run}",))
        else:
            await admission.abandon()
    return response


async def _log_panel_dismissal(state: DashboardState, agent_id: str) -> str:
    """Record a panel dismissal in the owning session's crew log.

    Answers one of :data:`DISMISSAL_LOG_ABSENT`,
    :data:`DISMISSAL_LOG_COMMITTED` or :data:`DISMISSAL_LOG_FAILED`. The last two
    are the distinction a boolean could not carry: both mean a unit holds this
    child, so the run exists and an unknown-id answer would be wrong, while only
    one of them means the card is actually cleared.

    This is the record the PANEL reads. Its durable half is a fold of the session's
    crew log, so the dismissal belongs there: kept anywhere else it is a second
    record of a fact about the session, reclaimed on its own schedule. The folder
    registry below this is the case in point -- it is keyed on the run's folder at
    both ends, so it forgets a dismissal when that folder is pruned, while the fold
    still draws the child the log kept.

    The owning UNIT is resolved in two steps, cheapest first.
    :func:`crew_log.emit.dismiss_child` answers from the emitter's own spawn pin,
    which is the unit the child's ``subagent/spawned`` was written to; the terminal
    report releases that pin, so it answers only for a child still running, and a
    gateway restart clears it entirely. Then the LOG is searched, over the units
    each live slot has run under -- which is the same question the panel's own read
    answers, and the only one that cannot name the wrong unit: a slot owns one ACP
    session id at a time, so a child dispatched before a reset sits in a retired
    unit that the slot's current id does not name.

    ``ABSENT`` when no unit holds the child, which is not a failure: there is then
    no folded card to clear, and the caller's folder record still answers for a
    pre-existing one. ``ABSENT`` also when the crew log is switched off, where an
    install that opted out of the record has no record to write to.

    Each append is waited on until it COMMITS, because the caller publishes a
    dismissal to the user on the strength of this answer, and once the run's folder
    has been reclaimed this entry is the only record of it.
    """
    try:
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log.resolve import UnitSearchFailed, unit_holding_child

        if not crew_log_emit.enabled():
            return DISMISSAL_LOG_ABSENT

        loop_wait = crew_log_emit.awaiting_commit

        async def _committed(emit_one) -> bool:
            return await loop_wait(emit_one, what=f"the panel dismissal for {agent_id}")

        pinned = False

        def _via_pin(on_settled) -> None:
            nonlocal pinned
            pinned = bool(crew_log_emit.dismiss_child(agent_id, on_settled=on_settled))
            if not pinned:
                # No pin, so nothing was queued and nothing will settle. Resolved
                # here rather than left to the timeout, which would spend the whole
                # bound before the unit search that is the real answer.
                on_settled(False)

        if await _committed(_via_pin):
            return DISMISSAL_LOG_COMMITTED
        if pinned:
            # The pin named the unit, so the run exists, and its append did not
            # commit. Searching the units would only queue a second entry into the
            # same wedged writer; the caller's retry is what should decide.
            return DISMISSAL_LOG_FAILED

        slots = [
            subagent_event_slot(effective_session_key(slot))
            for slot in list(getattr(state, "_slots", {}).values())
        ]
        for slot_key in slots:
            try:
                unit = await asyncio.to_thread(unit_holding_child, slot_key, agent_id)
            except UnitSearchFailed:
                # The store would not say whether this slot holds the child. Reading
                # that as "this slot does not" would let the loop finish and answer
                # ABSENT, which the caller turns into a 404 or a success -- an
                # obligation reported discharged that was never looked for.
                logger.debug(
                    "crew log: the unit search for %s under %s failed",
                    agent_id,
                    slot_key,
                    exc_info=True,
                )
                return DISMISSAL_LOG_FAILED
            if unit:
                landed = await _committed(
                    lambda on_settled, _unit=unit: crew_log_emit.on_subagent_dismissed(
                        _unit, agent_id=agent_id, on_settled=on_settled
                    )
                )
                return DISMISSAL_LOG_COMMITTED if landed else DISMISSAL_LOG_FAILED
        return DISMISSAL_LOG_ABSENT
    except Exception:
        # FAILED, not ABSENT. Everything that reaches here is a store or emitter
        # fault, and the caller turns ABSENT into a 404 or a plain success -- an
        # obligation reported discharged that was never looked for. The one case
        # that genuinely owes no record, a switched-off emitter, returns above
        # before anything here can fail.
        logger.debug("crew log: recording a panel dismissal failed", exc_info=True)
        return DISMISSAL_LOG_FAILED


def _stop_only_not_running(agent_id: str) -> web.Response:
    """``spawn_stop``'s answer for a run with nothing left to stop."""
    return web.json_response(
        {
            "error": f"not_running: run {agent_id} is not running or queued; nothing was stopped",
            "code": "not_running",
        },
        status=409,
    )


async def api_spawn_delete(request: web.Request) -> web.Response:
    """DELETE /api/spawn/{agent_id} — cancel a running subagent or remove a finished one.

    A spawn that was accepted and has not started is cancelled too, through the
    same queued stop ``POST .../release`` uses: it never starts, and the answer
    says ``cancelled`` with ``queued``. ``GET /api/spawn/{id}`` answers that id
    as ``queued``, so without this arm the same id fell through to the
    persisted-dismissal path below, a route for cards of FINISHED runs that an
    internal caller cannot use. Ownership is unchanged: the route sits behind
    ``_spawn_scope_refusal``, which owns a queued row by its session key.

    ``?stop_only=1`` (the ``spawn_stop`` tool) stops a running or queued run the
    same way, cancels a run waiting to retry or resume as a queued one, and
    answers 409 ``not_running`` where the route would otherwise
    dismiss a finished run, so a parent's stop never clears a card. A
    ``native:*`` id is answered 409 ``not_stoppable`` before any card change.
    """
    state: DashboardState = request.app["state"]
    agent_id = request.match_info["agent_id"]
    # ``spawn_stop``: the same stop, never the dismissal of a finished run.
    stop_only = request.query.get("stop_only") == "1"
    if stop_only and agent_id.startswith("native:"):
        # A harness-native child runs inside its parent's own turn, not as a run
        # ``spawn_run`` started; the card arm below can close the card while the
        # child goes on, so the parent's stop refuses it before touching the card.
        return web.json_response(
            {
                "error": f"not_stoppable: {agent_id} is a harness-native sub-agent, "
                "not a run spawn_run started; nothing was stopped",
                "code": "not_stoppable",
            },
            status=409,
        )
    # Harness-native subagents (native:* IDs not in SubagentManager)
    if agent_id.startswith("native:") and hasattr(state, "_native_cards"):
        card_info = getattr(state, "_native_cards", {}).get(agent_id)
        if card_info:
            from kiro_crew.dashboard.chat_runner import _native_card_feed
            from kiro_crew.dashboard.native_child_stop import harness_stops_native_child

            # A harness that can stop this one child is asked to, and the card
            # closes on the end the harness then reports, drawn as stopped.
            stopping = await harness_stops_native_child(state, card_info)
            # User-initiated cancellation is an auditable action (parity with
            # the managed path, which audits inside SubagentManager.cancel()).
            try:
                _sel().log_tool_invocation(
                    session_key=card_info["slot"],
                    source="subagent",
                    tool_name="cancel_native_subagent",
                    outcome="cancelled_by_user",
                    metadata={
                        "card_id": agent_id,
                        **({"harness_cancel": True} if stopping else {}),
                    },
                )
            except Exception:
                logger.debug("SEL audit failed for native cancel %s", agent_id, exc_info=True)
            if stopping:
                return web.json_response({"ok": True, "cancelled": True, "stopping": True})
            if agent_id not in state._native_cards:
                # The child ended while the harness was being asked: its own end
                # closed the card, and a second close would redraw it as stopped.
                return web.json_response({"ok": True, "cancelled": True})
            # Otherwise the child runs on inside its parent's process, out of reach,
            # so only the Activity card is closed: it stops showing "Starting...".
            state._native_cards.pop(agent_id, None)
            shown = ""
            # Persist the stop on the slot-owned tracker record so WS replay
            # (native_subagent_snapshots) reconstructs this card as STOPPED for
            # reconnecting clients — not as still-running or completed.
            try:
                _slot = state.get_slot(card_info["slot"])
                _rec = (
                    _slot._native_subagent_tracker.get(card_info.get("session_id", ""))
                    if _slot is not None
                    else None
                )
                if _slot is not None and _rec is not None and not _rec.get("done"):
                    _rec["done"] = True
                    _rec["done_at"] = time.time()
                    _rec["elapsed"] = time.time() - card_info.get("started", time.time())
                    _rec["error"] = None
                    _rec["stopped"] = True
                    _rec["outcome"] = "stopped"
                    # What the card showed stays; the marker stands in for nothing.
                    shown = _native_card_feed(_slot._native_subagent_output, agent_id)
                    _rec["result"] = shown or "(cancelled)"
            except Exception:
                logger.debug("native cancel: tracker update failed for %s", agent_id, exc_info=True)
            state.broadcast_ws(
                "subagent_done",
                {
                    "id": agent_id,
                    "slot": card_info["slot"],
                    "elapsed": time.time() - card_info.get("started", time.time()),
                    "error": None,
                    "stopped": True,
                    "task": "",
                    "agent": "",
                    "result": shown or "(cancelled)",
                },
            )
            return web.json_response({"ok": True, "cancelled": True})
        if stop_only:
            return _stop_only_not_running(agent_id)
        # Every completion path unregisters a card from ``_native_cards``, but
        # its slot still holds the record reconnect replay draws it from.
        # Dismissing marks that record, so a finished card stays cleared instead
        # of answering 404 and coming back on the next reconnect. As in the
        # persisted-run dismissal below, only a dashboard session passes: an app
        # token's claim names its app, and an internal caller's claim is absent
        # or names its app.
        request_app = request.get("app", "")
        if "app" not in request or request_app:
            _sel().log_api_access(
                caller=request_app or "unknown",
                operation="spawn.dismiss",
                outcome="denied",
                source="app_isolation",
                resources="dashboard-only dismissal of a native subagent card",
                error="app tokens cannot dismiss native subagent cards",
            )
            return app_token_refusal(
                "dismiss a finished native subagent card",
                "Dismiss the card from the dashboard instead.",
            )
        if not state.dismiss_native_subagent(agent_id):
            return web.json_response({"error": "not found"}, status=404)
        # The card is already cleared, so an audit failure must not turn the
        # answer into an error the panel would report as a failed dismissal.
        try:
            _sel().log_api_access(
                caller="dashboard",
                operation="spawn.dismiss",
                outcome="allowed",
                source="subagent",
                resources=f"native card {agent_id}",
            )
        except Exception:
            logger.debug("SEL audit failed for native dismissal %s", agent_id, exc_info=True)
        return web.json_response({"ok": True, "cancelled": False, "dismissed": True})
    manager = state.subagents
    info = manager.get(agent_id) if manager is not None else None
    if manager is not None and info is None:
        # Not a registered run: a spawn the gate is still holding, or a
        # persisted record. Only the former is cancelled here. A row that is
        # resuming already STARTED, so the card's stop keeps the answer the arms
        # below give an unregistered id. ``spawn_stop`` cancels it here too: its
        # ``retry_wait`` or ``recovering`` row is unstarted to the store
        # (``CLAIMABLE``), and left alone it runs the work the parent stopped.
        try:
            queued = await _queued_lookup(request, state, agent_id)
        except QueuedReadUnavailable:
            return _queue_unreadable()
        if queued is not None and (stop_only or not queued.resuming):
            cancelled = await manager.cancel_queued(
                agent_id,
                queued.parent_session_key,
                stop_origin="cancelled by its parent session",
            )
            if cancelled:
                return web.json_response({"ok": True, "cancelled": True, "queued": True})
            # It started (or another stop ended it) between the read and the
            # cancel: whatever it is now, the paths below answer for it.
            info = manager.get(agent_id)
    if stop_only and (manager is None or info is None):
        return _stop_only_not_running(agent_id)
    if manager is None or info is None:
        # A card the durable replay rebuilt has no manager entry -- after a
        # gateway restart that is every finished run -- so a flat 404 made those
        # cards undismissable: the delete failed, the banner showed, and the next
        # reconnect sent the card again. The dismissal is recorded against the
        # folder instead, which is the same record the live path writes.
        #
        # Dashboard owner only. That is exactly as wide as what the owner can
        # already see -- their sockets short-circuit visibility to every live slot
        # -- so no caller gains reach over a run it could not list. An app token
        # is refused rather than handed a route into another app's runs, and an
        # absent claim means the request never passed the auth middleware.
        request_app = request.get("app", "")
        if "app" not in request or request_app:
            _sel().log_api_access(
                caller=request_app or "unknown",
                operation="spawn.dismiss",
                outcome="denied",
                source="app_isolation",
                resources="dashboard-only dismissal of a persisted run",
                error="app tokens cannot dismiss persisted subagent runs",
            )
            return app_token_refusal(
                "dismiss a finished subagent run the gateway no longer tracks",
                "Dismiss the run's card from the dashboard instead.",
            )
        outcome = await asyncio.to_thread(record_panel_dismissal_outcome, agent_id)
        # The dismissal the PANEL reads: an entry in the owning session's crew log.
        # The panel's durable half is a fold of that log, so this is the record that
        # keeps the card cleared; the folder registry above is kept because
        # ``GET /api/spawn`` still reads the folders, and because a dismissal made
        # before this entry type existed lives only there.
        logged = await _log_panel_dismissal(state, agent_id)
        if outcome == DISMISSAL_NO_FOLDER and logged == DISMISSAL_LOG_ABSENT:
            # Nothing durable can rebuild this card -- no folder, and no log that
            # records the child -- so there is no run here to speak of. Same answer
            # as before for a truly unknown id.
            return web.json_response({"error": "not found"}, status=404)
        if outcome == DISMISSAL_FAILED or logged == DISMISSAL_LOG_FAILED:
            # One of the two records was owed and did not land, so the dismissal is
            # at best partial and the card comes back on a reader that still holds
            # its own record. The folder half feeds ``GET /api/spawn``; the log half
            # feeds the panel, and once the run's folder is reclaimed it is the only
            # record there is. Answering ok would claim a dismissal a reader goes on
            # contradicting, with nothing anywhere saying which half failed, so the
            # caller cannot retry the one that did not land.
            _sel().log_api_access(
                caller="internal",
                operation="spawn.dismiss",
                outcome="denied",
                source="subagent",
                resources=f"persisted run {agent_id}",
                error="the dismissal record could not be written",
            )
            return web.json_response(
                {"error": "dismissal not recorded", "code": "dismissal_unwritable"}, status=503
            )
        _sel().log_api_access(
            caller="internal",
            operation="spawn.dismiss",
            outcome="allowed",
            source="subagent",
            resources=f"persisted run {agent_id}",
        )
        return web.json_response({"ok": True, "cancelled": False, "dismissed": True})
    if stop_only and (info.done or info._ending_claimed):
        # A finished run has nothing to stop, whatever its queue row still says.
        return _stop_only_not_running(agent_id)
    if stop_only and not (info.queued or info._reap_started or info._stop_origin):
        # The parent's stop names the parent, as the queued stop above does; the
        # first stopper keeps the record, as in the parent-end teardown.
        info._stop_origin = "cancelled by its parent session"
    cancelled = await manager.cancel(agent_id)
    if not cancelled and stop_only:
        return _stop_only_not_running(agent_id)
    if not cancelled:
        settlement = await manager.settle_before_delete(agent_id)
        if settlement == "pending":
            return web.json_response(
                {
                    "error": "completion delivery is still pending",
                    "code": "completion_delivery_pending",
                },
                status=409,
            )
    return web.json_response({"ok": True, "cancelled": cancelled})


async def api_spawn_stop_all(request: web.Request) -> web.Response:
    """POST /api/spawn/stop-all — stop one chat's running and queued subagents."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "spawn.stop_all")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    request_app = request.get("app", "")
    if "app" not in request or request_app:
        _sel().log_api_access(
            caller=request_app or "unknown",
            operation="spawn.stop_all",
            outcome="denied",
            source="app_isolation",
            resources="dashboard-only bulk cancellation",
            error="app tokens cannot stop dashboard subagent waves",
        )
        return app_token_refusal(
            "stop every subagent of a chat at once",
            "Stop them from the dashboard instead.",
        )
    if not state.subagents:
        return web.json_response(
            {"error": "subagents not available", "code": "subagents_unavailable"},
            status=503,
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    slot_name = body.get("slot") if isinstance(body, dict) else None
    if not isinstance(slot_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", slot_name):
        return web.json_response(
            {"error": "valid slot is required", "code": "invalid_slot"}, status=400
        )
    from kiro_crew.dashboard.slot_ownership import hold_for_chats

    if (held := await hold_for_chats(request, slot_name)) is not None:
        return held
    slot = state.get_slot(slot_name)
    if slot is None:
        return web.json_response({"error": "slot not found", "code": "slot_not_found"}, status=404)
    _, refusal = await internal_memory_scope(
        request, "spawn.stop_all", claimed_session=effective_session_key(slot)
    )
    if refusal is not None:
        return refusal
    # Counted before the first await: the manager's stop below answers only once the
    # runs it stopped have reported to the parent, which a running turn holds back,
    # and by then the engine's sub-agents may have ended and their cards closed.
    engine = _open_engine_subagents(slot)
    # Both stops start together, the manager's first, so its queue is emptied
    # before anything else runs and the turn's stop does not wait on its reports.
    stops: list[Any] = [state.subagents.cancel_for_parent(effective_session_key(slot))]
    if engine:
        # The KAS engine has no request that stops its sub-agents while the turn
        # goes on, so the turn's own stop is the one that reaches them; it ends
        # the parent's answer too. A second press never escalates to a kill.
        # circular import: chat_handlers loads most of the dashboard.
        from kiro_crew import crew_pause
        from kiro_crew.dashboard.chat_handlers import stop_slot_turn

        # A person's Stop: Resume all does not continue this turn.
        stops.append(crew_pause.stop_for_person(slot, stop_slot_turn(state, slot, escalate=False)))
    running, queued = (await asyncio.gather(*stops))[0]
    answer: dict[str, Any] = {
        "ok": True,
        "stopped": running + queued,
        "running": running,
        "queued": queued,
    }
    if engine:
        answer["engine"] = engine
    return web.json_response(answer)


def _open_engine_subagents(slot: Any) -> int:
    """How many engine-run sub-agents the slot's running KAS turn holds open.

    They are the turn's open ``native:`` cards (``chat_turn/native_cards``) on a
    KAS client that the engine path marked ``engine``
    (``dashboard.engine_subagent_cards``), the mark the page's chip counts for its
    "Stop all and the answer" label; a background card carried from an earlier turn
    is not this turn's. Any other native card on KAS (a custom agent's own
    sub-agent, a chat registered with the preview off) is not counted, so Stop all
    leaves that chat's turn running.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    client = getattr(slot, "_acp_client", None)
    on_kas = getattr(client, "backend", "") == ACP_BACKEND_KAS
    tracker = getattr(slot, "_native_subagent_tracker", None) or {}
    return sum(
        1
        for record in (tracker.values() if on_kas and getattr(slot, "running", False) else ())
        if isinstance(record, dict)
        and record.get("engine") is True
        and not record.get("done")
        and not record.get("background")
    )
