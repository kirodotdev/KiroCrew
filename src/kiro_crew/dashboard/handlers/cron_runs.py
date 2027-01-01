"""Running a cron job and reading what its runs did.

Run now, cancel, acknowledge a notification and open the last result in a chat,
and the run history of one job or of every job.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable
from datetime import datetime, timezone
from functools import partial
from typing import Any

from aiohttp import web

from kiro_crew.cron import CronPauseNotSaved, CronStoreBusy, CronStoreUnreadable
from kiro_crew.cron_history import history_job_name
from kiro_crew.dashboard.chat_persistence import _restore_dismissed_source_links
from kiro_crew.dashboard.cron_inject import (
    apply_cron_source_links_off,
    apply_cron_turn_timeout,
    hydrate_slot_from_history,
    inject_cron_result_to_dashboard,
    prefetch_cron_dismissed,
    read_cron_tab_rows,
    restore_cron_turn_timeout,
    seed_minted_cron_tab,
    stored_cron_line,
    take_stored_created_at,
)
from kiro_crew.dashboard.cron_note_ack import (
    clear_cron_item_recorded,
    cron_ack_pending,
    cron_item_pending,
    cron_note_transition,
    mark_cron_item_recorded,
    new_ack_id,
    recorded_cron_item,
)
from kiro_crew.dashboard.handlers._shared import (
    _owner_denial_response,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.cron_shared import (
    _CRON_BUSY_BODY,
    _CRON_BUSY_STATUS,
    _app_caller,
    _audit_app_cron,
    _cron_unreadable_response,
    _invalid_path_id_response,
    _refuse_foreign_app_job,
    _refuse_teammate_routine,
)
from kiro_crew.dashboard.notification_coordinator import unsaved
from kiro_crew.dashboard.slot_ownership import app_holds_gateway_key
from kiro_crew.dashboard.slot_persistence.metadata_values import _mark_source_links_off_unread
from kiro_crew.dashboard.state import DashboardState, SlotOrigin, note_crew_log_class
from kiro_crew.notifications import inbox
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.shared_crew.admission_entry import run_initiator

from ._shared import (
    RouteGuard,
    _audit_member_scope_decision,
    dashboard_owner_surface_guard,
    guard_owner_surface_routes,
    internal_memory_scope,
    member_request_scope,
    member_scope_denied_refusal,
    owner_surface_guard,
    read_bounded_json,
)


def _member_own_job_guard(operation: str, fallback: RouteGuard) -> RouteGuard:
    """Admit a member session to its OWN job's run or history; else ``fallback``.

    The cron MCP server names the calling session on ``cron_trigger`` and the
    ``cron_list`` history read, so a member bound to a private store reaches
    these routes as that member. The owner-surface check refuses every member
    caller, which would refuse it its own job. A job whose ``session_key`` is
    the verified calling session is that member's own; any other job id,
    including a missing one, gets the owner-surface refusal unchanged. The read
    is strict: a store that cannot confirm the owner answers 409, never admits.
    A caller with no member store goes to ``fallback`` as before.

    Every member decision here writes one SEL row through the member-scope writer
    (``_audit_member_scope_decision``), off the event loop as every member denial
    is, with ``session=<key> job_id=<id>`` in its resources: allowed, denied, or
    error for a store that could not confirm the owner. The other returns write
    their own row: ``internal_memory_scope`` for an unverified identity, and for a
    caller that is not a member, ``fallback`` and the route behind it (the app gate's
    ``_audit_app_cron`` rows; the owner check's refusal row; the owner's own call is
    not a member decision).
    """

    async def guard(request: web.Request) -> web.Response | None:
        store, refusal = await internal_memory_scope(request, operation)
        if refusal is not None:
            return refusal
        if store is None:
            return await fallback(request)
        session = (await member_request_scope(request)).session or ""
        job_id = request.match_info.get("job_id", "")
        valid_id = _invalid_path_id_response(job_id, "job_id") is None
        # A path id that fails the shape check is left out of the row.
        named = f"session={session} job_id={job_id if valid_id else ''}"
        if session and valid_id:
            state: DashboardState = request.app["state"]
            try:
                job = await state.crons.get_job_async(job_id, strict=True)
            except CronStoreBusy:
                await _audit_member_scope_decision(operation, "error", "cron store busy", named)
                return web.json_response(
                    {
                        "error": _CRON_BUSY_BODY["error"],
                        "retryable": True,
                        "code": "cron_store_busy",
                    },
                    status=409,
                )
            except CronStoreUnreadable as exc:
                await _audit_member_scope_decision(
                    operation, "error", "cron store unreadable", named
                )
                return _cron_unreadable_response(exc)
            if job is not None and getattr(job, "session_key", None) == session:
                await _audit_member_scope_decision(operation, "allowed", "", named)
                return None
        return await member_scope_denied_refusal(operation, named)

    return guard


async def _foreign_job_refusal(
    request: web.Request, job_id: str, *, missing_ok: bool = False
) -> web.Response | None:
    """Refuse a sandboxed internal caller on a job it did not create and is not.

    The job's own ``cron:<id>`` and the session that created it (``session_key``,
    the scope the cron MCP tools use) are its owners, read strictly: a store that
    cannot confirm the owner answers 409, never admits. A missing job has no owner,
    so it is refused 403, except with *missing_ok* (run, cancel), where it gets a
    plain 404: the route's own 404 names the last run, which only an owner may read.
    """
    # Local: a module-level name here would be served by the ``cron`` facade.
    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

    if not await _sandboxed.is_sandboxed_internal_caller(request):
        return None
    try:
        job = await request.app["state"].crons.get_job_async(job_id, strict=True)
    except (CronStoreBusy, CronStoreUnreadable) as exc:
        await _audit_store_unconfirmed(request, exc, "crons.owner_check", f"job_id={job_id}")
        return _store_unconfirmed(exc)
    if job is None and missing_ok:
        return web.json_response({"error": "job not found", "code": "job_not_found"}, status=404)
    owner = str(getattr(job, "session_key", "") or "") if job else ""
    return await _sandboxed.own_target_refusal(request, owner, f"cron:{job_id}" if job else "")


async def _audit_store_unconfirmed(
    request: web.Request, exc: Exception, operation: str, resources: str
) -> None:
    """The ``error`` row for a sandboxed owner check the cron store could not answer."""
    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

    reason = "cron store busy" if isinstance(exc, CronStoreBusy) else "cron store unreadable"
    await _sandboxed.audit(
        request,
        await _sandboxed.attested_session(request),
        reason,
        outcome="error",
        operation=operation,
        resources=resources,
    )


async def _sandboxed_caller(request: web.Request) -> bool:
    """Whether *request* is a sandboxed internal caller (``sandboxed_internal_caller``)."""
    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

    return await _sandboxed.is_sandboxed_internal_caller(request)


async def _audit_sandboxed_ack_denial(request: web.Request, job_id: str) -> None:
    """The ``denied`` row for a sandboxed ack naming another job's notification."""
    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

    session = await _sandboxed.attested_session(request)
    await _sandboxed.audit(
        request,
        session,
        "the notification is not this job's",
        operation="crons.ack",
        resources=f"job_id={job_id}",
    )


async def _sandboxed_own_jobs(
    request: web.Request, state: DashboardState
) -> set[str] | web.Response | None:
    """The ids of a sandboxed internal caller's own jobs, its refusal, or ``None`` for others."""
    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

    if not await _sandboxed.is_sandboxed_internal_caller(request):
        return None
    session = await _sandboxed.attested_session(request)
    if not session:
        await _sandboxed.audit(request, "", "names no attested session; not a host process")
        return _sandboxed.session_required()
    try:
        jobs = await state.crons.list_jobs_async(include_disabled=True, strict=True)
    except (CronStoreBusy, CronStoreUnreadable) as exc:
        await _audit_store_unconfirmed(request, exc, "crons.history_all", "")
        return _store_unconfirmed(exc)
    own = {
        j.id
        for j in jobs
        if _sandboxed.owns_target(session, str(j.session_key or ""), f"cron:{j.id}")
    }
    # The ownership filter is an access decision on a GET, which nothing else records.
    await _sandboxed.audit(
        request,
        session,
        outcome="allowed",
        operation="crons.history_all",
        resources=f"jobs={len(own)}",
    )
    return own


def _store_unconfirmed(exc: Exception) -> web.Response:
    """409 when the store cannot confirm a job's owner: busy (retryable) or unreadable."""
    if isinstance(exc, CronStoreUnreadable):
        return _cron_unreadable_response(exc)
    return web.json_response(
        {"error": _CRON_BUSY_BODY["error"], "retryable": True, "code": "cron_store_busy"},
        status=409,
    )


async def _run_target_missing(state: DashboardState, job_id: str) -> web.Response:
    """The 404 for a run of a missing job, naming its last run when history kept one.

    A one-shot is removed after it runs but keeps its run history, so a trigger
    after the run can say the job ran rather than that it never existed.
    """
    # Local: a module-level name here would be served by the ``cron`` facade.
    from kiro_crew.cron_trigger import RAN_AND_REMOVED_CODE

    try:
        rows, _total = await state.crons.get_history().get_job_history(job_id, 0, 1)
    except ValueError:
        rows = []
    started = rows[0].get("started_at") if rows else None
    when = ""
    if isinstance(started, (int, float)) and not isinstance(started, bool) and started > 0:
        try:
            when = datetime.fromtimestamp(started, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        except (OverflowError, OSError, ValueError):
            when = ""
    if not when:
        return web.json_response({"error": "job not found", "code": "job_not_found"}, status=404)
    return web.json_response(
        {
            "error": f"job not found: it already ran at {when} and was removed",
            "code": RAN_AND_REMOVED_CODE,
            "last_run_at": started,
        },
        status=404,
    )


async def api_cron_run(request: web.Request) -> web.Response:
    """POST /api/crons/{id}/run — trigger immediate execution."""
    if request.get("app") == "":
        owner_denied = await require_owner_dashboard_request(request, "crons.run")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.run")
    if app_denied is not None:
        return app_denied
    if (foreign := await _foreign_job_refusal(request, job_id, missing_ok=True)) is not None:
        return foreign
    if (owners := await _refuse_teammate_routine(request, job_id)) is not None:
        return owners
    # Freshness-guaranteed lookup: this endpoint is handed a job id minted by
    # ANOTHER process (`kirocrew cron add`, the MCP cron_add tool), which writes
    # crons.json directly. The cache-only `list_jobs()` would not see that job
    # until the timer tick refreshes the in-memory snapshot (≤_TIMER_POLL_SECS),
    # so triggering a just-created job 404'd for up to that long. Same rationale
    # as the list GET (api_crons); the read runs in a worker thread, so the loop is
    # not blocked.
    job = await state.crons.get_job_async(job_id)
    owner = str(getattr(job, "created_by", ""))
    if owner.startswith("app:"):
        from kiro_crew.apps import boot_start

        app_name = owner.removeprefix("app:")
        if boot_start.is_starting(app_name, backend=True):
            # That app's start brings its backend up and matches its stored jobs to its
            # current manifest, which can remove this one.
            starting = await boot_start.start_or_refuse(app_name, backend=True)
            if starting is not None:
                return starting
            job = await state.crons.get_job_async(job_id)
    if not job:
        # The lookup above refreshed the unreadable-store latch: an unreadable store loads
        # as an empty list, so a missing job there is not a job that never existed.
        try:
            state.crons.raise_if_store_unreadable()
        except CronStoreUnreadable as exc:
            return _cron_unreadable_response(exc)
        return await _run_target_missing(state, job_id)
    # Admitted under the person who asked for it, as their own turns are.
    initiator = await run_initiator(request)
    # trigger_run is await-free, so although the awaits above let two concurrent
    # requests both reach it, only one passes its guard.
    # Local: a module-level name here would be served by the ``cron`` facade.
    from kiro_crew.cron_trigger import ALREADY_RUNNING_CODE

    if getattr(state.crons, "claims_held", lambda: False)() is True:
        # A restart's committed hold stands (restart_gate._arm_commit_hold): a
        # run started now would be cut by the stop that follows, so none starts.
        return web.json_response(
            {
                "error": "the gateway is restarting; connect again once it is back",
                "code": "restarting",
            },
            status=409,
        )
    if not state.crons.trigger_run(job_id, initiator=initiator):
        return web.json_response(
            {"error": "job is already running", "code": ALREADY_RUNNING_CODE}, status=409
        )
    state.push_refresh("crons")
    safe_name = redact_credentials(redact_exfiltration_urls(job.name)[0])[0]
    return web.json_response({"ok": True, "name": safe_name})


async def api_cron_cancel(request: web.Request) -> web.Response:
    """POST /api/crons/{id}/cancel — cancel a running execution."""
    if request.get("app") == "":
        owner_denied = await require_owner_dashboard_request(request, "crons.cancel")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.cancel")
    if app_denied is not None:
        return app_denied
    if (foreign := await _foreign_job_refusal(request, job_id, missing_ok=True)) is not None:
        return foreign
    jobs = state.crons.list_jobs(include_disabled=True)
    job = next((j for j in jobs if j.id == job_id), None)
    if not job:
        # A job another process just added is not in the cache until the next timer
        # refresh: read the store before answering that it is missing. The same read
        # refreshes the unreadable-store latch, which an empty list cannot tell apart.
        jobs = await state.crons.list_jobs_async(include_disabled=True)
        job = next((j for j in jobs if j.id == job_id), None)
    if not job:
        try:
            state.crons.raise_if_store_unreadable()
        except CronStoreUnreadable as exc:
            return _cron_unreadable_response(exc)
        return web.json_response({"error": "job not found"}, status=404)
    try:
        cancelled = await state.crons.cancel(job_id)
    except CronPauseNotSaved as exc:
        # The run is cancelled; only the one-shot's pause did not reach the store.
        state.push_refresh("crons")
        return web.json_response(
            {"error": str(exc), "code": "cron_pause_not_saved", "retryable": False},
            status=409,
        )
    if not cancelled:
        return web.json_response({"error": "job is not running"}, status=409)
    state.push_refresh("crons")
    safe_name = redact_credentials(redact_exfiltration_urls(job.name)[0])[0]
    return web.json_response({"ok": True, "name": safe_name})


async def api_cron_to_chat(request: web.Request) -> web.Response:
    """POST /api/crons/{id}/to-chat — open last result in a chat session."""
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.to_chat")
    if app_denied is not None:
        return app_denied
    if (foreign := await _foreign_job_refusal(request, job_id)) is not None:
        return foreign
    from kiro_crew.chat_names import ClearedName

    slot_name = ClearedName(f"cron-{job_id}")
    # Imported here: a module-level name would join the cron handlers facade's served set.
    from kiro_crew.dashboard import tab_waits

    await tab_waits.until_free(state, slot_name)
    # The job's tab key is held by an app's or a script cron's slot: it is not adopted (see
    # slot_ownership.app_holds_gateway_key), so there is no tab to open.
    if app_holds_gateway_key(
        state, slot_name, "cron.to_chat", actor=str(request.get("app") or "dashboard")
    ):
        return web.json_response(
            {"error": "this job's chat tab is unavailable", "code": "cron_slot_unavailable"},
            status=409,
        )
    jobs = state.crons.list_jobs(include_disabled=True)
    job = next((j for j in jobs if j.id == job_id), None)
    if job:
        tab = (
            await asyncio.to_thread(read_cron_tab_rows, state.conversation_log, f"cron:{job.id}")
            if state.conversation_log
            else None
        )
        # Re-surfacing a stored result, not delivering a fresh run: the prompt
        # that produced it is not recoverable from live config -- see
        # inject_cron_result_to_dashboard's ``include_prompt``.
        inject_cron_result_to_dashboard(
            state,
            job,
            job.last_result or "",
            history=tab,
            dismissed=await prefetch_cron_dismissed(state, job.id),
            stored_line=await stored_cron_line(state, job.id),
            include_prompt=False,
        )
        await restore_cron_turn_timeout(state, job.id)
    else:
        # Job deleted (one-shot with delete_after_run). Create slot from history or notification.
        session_key = f"cron:{job_id}"
        history, hidden = (
            await asyncio.to_thread(read_cron_tab_rows, state.conversation_log, session_key)
            if state.conversation_log
            else ([], (0, 0))
        )
        if history:
            # Read before the mint, so the folder and marks are on the tab before
            # any await (a flush there would otherwise save the tab without them).
            stored_line = await stored_cron_line(state, job_id)
            slot = state.get_or_create_slot(name=slot_name, agent="", origin=SlotOrigin.CRON)
            if not slot.linked_session_key:
                slot.linked_session_key = session_key
                take_stored_created_at(slot, stored_line)
                # A cron link is exempt from the channel class, so this records nothing
                # in practice -- it is here so that EVERY assignment site reaches the
                # recorder and the derived pin needs no exception for this one.
                note_crew_log_class(state, slot)
                from kiro_crew.dashboard.transcript_binding import (
                    bind_transcript,
                    mark_turn_timeout_unread,
                )

                bind_transcript(state, slot)
                hydrate_slot_from_history(slot, history, hidden)
                # Mark dismissed-UNHYDRATED before the off-loop read: the slot is
                # now bound + dirty with an empty in-memory set, and a periodic
                # flush during the await would otherwise serialize [] over the
                # transcript's real dismissals. With the flag False any such flush
                # carries the on-disk line forward instead. A readable restore
                # below then hydrates it; an unreadable read leaves it deferred.
                #
                # CLEAR the in-memory set here rather than trusting
                # ``get_or_create_slot`` to have done it: this slot object may be
                # a REUSED ``cron-{id}`` slot that still carries a PRIOR binding's
                # dismissal. If that stale key survived and the metadata read came
                # back UNREADABLE (so the authoritative restore below is skipped),
                # the deferred union-carry flush would fold the foreign key into
                # this ``session_key`` transcript and hide its matching chip. An
                # empty set means the union carries only the transcript's own
                # on-disk dismissals; the readable restore replaces it wholesale.
                slot._dismissed_source_links = set()
                slot.invalidate_source_links()
                slot._dismissed_hydrated = False
                # The tab's own turn time limit is unread for the same reason:
                # its saves carry the on-disk value until the read below lands.
                mark_turn_timeout_unread(state, slot)
                # So is its chips-off switch.
                _mark_source_links_off_unread(slot)
                # The folder the closed tab was filed in, and its pin, tags, colour
                # and project directory, set before the read below so a flush during
                # it keeps them.
                seed_minted_cron_tab(state, slot, stored_line)
                if state.conversation_log is not None:
                    try:
                        _meta, _readable = await asyncio.to_thread(
                            state.conversation_log.get_metadata_status, session_key
                        )
                    except Exception:
                        _meta, _readable = {}, False
                    if _readable:
                        _restore_dismissed_source_links(slot, _meta.get("dismissed_source_links"))
                        # The read is a rebind window: a limit the user set while
                        # it ran wins over the older line, and a tab now bound to
                        # another transcript takes nothing from this one.
                        if slot.linked_session_key == session_key:
                            apply_cron_turn_timeout(slot, _meta)
                            apply_cron_source_links_off(slot, _meta)
        else:
            # No session log — fall back to the job's bell notes. The log is held
            # oldest first, so the last result is the newest note carrying one
            # (``result_ts``), as ``job.last_result`` is for a live job, else the
            # newest note naming the job.
            # An offer names the job for Convert but carries no run result.
            notes = [
                n
                for n in reversed(state._notification_log)
                if n.get("job_id") == job_id and not n.get("script_offer")
            ]
            notif = next((n for n in notes if n.get("result_ts")), notes[0] if notes else None)
            if not notif:
                return web.json_response({"error": "job not found"}, status=404)
            slot = state.get_or_create_slot(name=slot_name, agent="", origin=SlotOrigin.CRON)
            body = notif.get("body", "")
            if body:
                body, _ = redact_exfiltration_urls(body)
                body, _ = redact_credentials(body)
                if not any(message.get("content") == body for message in slot.messages):
                    slot.append("assistant", body, "msg msg-a")
        state.push_slots_update()
    return web.json_response({"ok": True, "slot": slot_name})


async def api_cron_ack(request: web.Request) -> web.Response:
    """POST /api/crons/{id}/ack — acknowledge a cron notification."""
    if request.get("app") == "":
        owner_denied = await require_owner_dashboard_request(request, "crons.ack")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.ack")
    if app_denied is not None:
        return app_denied
    if (foreign := await _foreign_job_refusal(request, job_id)) is not None:
        return foreign
    # Default cap: the body is a short summary + notification ts. allow_absent
    # keeps the missing-body-means-defaults contract; see api_cron_enable.
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    summary: Any = body.get("summary", "acknowledged")
    # The store keeps ``summary[:500]``. A value with no slice (null, a number,
    # a boolean, an object) raised there and answered 500, so it is refused
    # before anything is written. A list slices, and still saves.
    if not isinstance(body.get("summary", ""), (str, list)):
        return web.json_response(
            {"error": "'summary' must be a string", "code": "invalid_summary"}, status=400
        )
    notification_ts = body.get("ts", "")
    # An app may mark read only a notification of the job it just passed:
    # the same ts / kind / job_id match api_notification_unack makes.
    # A sandboxed agent, held to its own job above, is held to that job's notes too.
    app = _app_caller(request)
    if notification_ts and (app or await _sandboxed_caller(request)):
        if not any(
            n.get("ts") == notification_ts and n.get("kind") == "cron" and n.get("job_id") == job_id
            for n in state._notification_log
        ):
            if app:
                _audit_app_cron(app, "crons.ack", "denied", job_id)
            else:
                await _audit_sandboxed_ack_denial(request, job_id)
            return _owner_denial_response(request)
    if not notification_ts:
        ok, refused = await _cron_write(state.crons.ack_job_async(job_id, summary))
        # No such job: nothing was saved and no retry can save it, which
        # ``code`` tells the client apart from a busy store.
        return refused or web.json_response(
            {"ok": True} if ok else {"ok": False, "code": "job_not_found"}
        )
    # The steps and what an interrupted one leaves behind: ``cron_note_ack``. One step per
    # note, so two overlapping acks (a double click) cannot both add an entry.
    async with cron_note_transition(state, notification_ts):
        recorded = recorded_cron_item(state, notification_ts, job_id)
        step = cron_item_pending(state, notification_ts)
        if recorded is not None and step == "unack":
            # The person marked it unread and the job may still hold the old entry.
            _, refused = await _cron_write(state.crons.unack_job_async(*recorded))
            if refused is not None:
                return refused
            clear_cron_item_recorded(state, notification_ts)
            recorded = None
        if recorded is None or step == "ack":
            ack_id = recorded[1] if recorded else new_ack_id()
            if recorded is None and mark_cron_item_recorded(
                state, notification_ts, job_id, ack_id, pending="ack"
            ):
                if not await state._rewrite_notifications_async():
                    clear_cron_item_recorded(state, notification_ts)
                    return _note_not_saved()
            # The job keeps receipts only with Smart notification on: off, it is as before.
            pending = partial(cron_ack_pending, state) if inbox.enabled() else None
            ok, refused = await _cron_write(
                state.crons.ack_job_async(job_id, summary, ack_id, pending=pending)
            )
            if refused is not None:
                return refused
            if not ok:
                # Nothing was saved (the job is gone), so the note stays unread:
                # marking it read would show "Acknowledged" on the next load.
                return web.json_response({"ok": False, "code": "job_not_found"})
            mark_cron_item_recorded(state, notification_ts, job_id, ack_id, pending="")
        # The job holds the acknowledgment. A read mark that could not be saved leaves the
        # note unread, which the answer says, and the next press saves only that.
        read = await state.ack_notification(notification_ts)
        if unsaved(state, notification_ts, read):
            return _note_not_saved()
    return web.json_response({"ok": True})


def _note_not_saved() -> web.Response:
    """The answer when the notification's half of an ack could not be written."""
    return web.json_response(
        {"error": "Couldn't save the notification change.", "code": "persist_failed"},
        status=500,
    )


async def _cron_write(write: Awaitable[bool]) -> tuple[bool, web.Response | None]:
    """Await one cron store write: ``(ok, None)``, or the store's refusal."""
    try:
        return await write, None
    except CronStoreBusy:
        return False, web.json_response(_CRON_BUSY_BODY, status=_CRON_BUSY_STATUS)
    except CronStoreUnreadable as exc:
        return False, _cron_unreadable_response(exc)


# The most runs one history page returns. The in-tree callers ask for 10, 21 and
# 40 (JobLogsView, ExecutionsView, mcp_cron_list_render).
_HISTORY_PAGE_MAX = 200


def _history_page(request: web.Request) -> tuple[int, int]:
    """``(limit, offset)`` for a history read, folded into a real page.

    Both reads end in a Python list slice, where a negative bound counts from
    the END: ``offset=-3`` would return the three oldest runs and ``limit=-1``
    every run but one. So ``offset`` folds to ``>= 0`` and ``limit`` to
    ``[1, _HISTORY_PAGE_MAX]``. A non-integer keeps the default, as before.
    """
    try:
        limit = int(request.query.get("limit", "20"))
    except (ValueError, TypeError):
        limit = 20
    try:
        offset = int(request.query.get("offset", "0"))
    except (ValueError, TypeError):
        offset = 0
    return max(1, min(limit, _HISTORY_PAGE_MAX)), max(0, offset)


async def api_cron_history(request: web.Request) -> web.Response:
    """GET /api/crons/{id}/history — paginated execution history (no trace).

    ``hide_idle=1`` leaves out scheduled script runs that ended in Skip() and
    counts them in ``idle_hidden``.
    """
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.history")
    if app_denied is not None:
        return app_denied
    if (foreign := await _foreign_job_refusal(request, job_id)) is not None:
        return foreign
    limit, offset = _history_page(request)
    history = state.crons.get_history()
    idle_hidden = 0
    if request.query.get("hide_idle") == "1":
        # Filtered before paging, so page 1 starts at the newest run that did
        # something. A manual run stays: someone asked to see it.
        rows, _ = await history.get_job_history(job_id, limit=sys.maxsize, offset=0)
        shown = [r for r in rows if not (r.get("idle") and r.get("trigger") != "manual")]
        idle_hidden = len(rows) - len(shown)
        runs, total = shown[offset : offset + limit], len(shown)
    else:
        runs, total = await history.get_job_history(job_id, limit=limit, offset=offset)
    for run in runs:
        for key in ("job_name", "summary", "error"):
            if run.get(key):
                run[key] = redact_credentials(redact_exfiltration_urls(run[key])[0])[0]
    return web.json_response({"runs": runs, "total": total, "idle_hidden": idle_hidden})


async def api_cron_history_detail(request: web.Request) -> web.Response:
    """GET /api/crons/{id}/history/{run_id} — full run detail with trace."""
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    run_id = request.match_info["run_id"]
    if (_e := _invalid_path_id_response(run_id, "run_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.history_detail")
    if app_denied is not None:
        return app_denied
    if (foreign := await _foreign_job_refusal(request, job_id)) is not None:
        return foreign
    detail = await state.crons.get_history().get_run_detail(job_id, run_id)
    if not detail:
        return web.json_response({"error": "run not found"}, status=404)
    for key in ("job_name", "summary", "trace", "error"):
        if detail.get(key):
            detail[key] = redact_credentials(redact_exfiltration_urls(detail[key])[0])[0]
    return web.json_response(detail)


async def api_cron_history_all(request: web.Request) -> web.Response:
    """GET /api/crons/history — unified history across all jobs, enriched with job_name."""
    state: DashboardState = request.app["state"]
    job_id = request.query.get("job_id")
    limit, offset = _history_page(request)
    app = _app_caller(request)
    if app:
        # An app sees only the runs of jobs it owns, judged by the same
        # ``created_by`` stamp ``_refuse_foreign_app_job`` reads. The store
        # filters before pagination so ``total`` counts the app's own runs; the
        # read is bounded because each job file is capped by
        # ``cron_max_records_per_job`` and the index by ``cron_max_index_records``.
        # Function-local import for the reason ``api_crons`` gives.
        from kiro_crew.apps.cron_sdk import app_owner_name

        owned = {
            j.id
            for j in state.crons.list_jobs(include_disabled=True)
            if app_owner_name(j.created_by) == app
        }
        runs, total = await state.crons.get_history().get_all_history(
            job_ids=owned & {job_id} if job_id else owned, limit=limit, offset=offset
        )
        # Record the ownership scoping decision: this branch applies an
        # access-control filter to an app token's read, and token-auth events
        # log only authentication while dashboard GET auditing is excluded, so
        # without this SEL row no event records that the app was confined to its
        # own runs. One row per request on this on-demand (not polled) route.
        _audit_app_cron(app, "crons.history_all", "allowed", f"rows={total}")
    elif (own := await _sandboxed_own_jobs(request, state)) is not None:
        if isinstance(own, web.Response):
            return own
        # A sandboxed agent sees only the runs of its own jobs, as the per-job read.
        runs, total = await state.crons.get_history().get_all_history(
            job_ids=own & {job_id} if job_id else own, limit=limit, offset=offset
        )
    else:
        runs, total = await state.crons.get_history().get_all_history(
            job_ids=[job_id] if job_id else None, limit=limit, offset=offset
        )
    # Enrich with job_name
    names = {j.id: j.name for j in state.crons.list_jobs(include_disabled=True)}
    for run in runs:
        run["job_name"] = history_job_name(run, names)
        # A Bot's check-ins are live jobs that ``GET /api/crons`` does not list.
        # A plain yes or no from the jobs loaded now, the same that name the run: with
        # an unreadable store ``GET /api/crons`` fails, and the page says so.
        run["job_exists"] = run.get("job_id") in names
        for key in ("job_name", "summary", "trace", "error"):
            if run.get(key):
                run[key] = redact_credentials(redact_exfiltration_urls(run[key])[0])[0]
    return web.json_response({"runs": runs, "total": total})


# Every api_* handler in this module is an owner surface, so a private member's
# internal call is refused before it runs, and so is a dashboard session that is
# neither the owner nor a teammate: a run's summary, trace and error are the owner's.
# The writes ask the owner gate in their bodies, so a refusal keeps its own audit
# name (``crons.run``, ``crons.ack``, ``crons.cancel``).
guard_owner_surface_routes(
    globals(),
    member_scoped=frozenset(),
    resource_scoped={
        **{name: owner_surface_guard(name) for name in ("api_cron_ack", "api_cron_cancel")},
        # A member session may run and read the history of its own job only.
        "api_cron_run": _member_own_job_guard("api_cron_run", owner_surface_guard("api_cron_run")),
        "api_cron_history": _member_own_job_guard(
            "api_cron_history", dashboard_owner_surface_guard("api_cron_history")
        ),
    },
    dashboard_owner_only=True,
)
