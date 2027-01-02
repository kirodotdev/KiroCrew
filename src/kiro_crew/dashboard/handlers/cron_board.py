"""The cron page's job list and the folders it groups jobs into.

``GET /api/crons``, ``GET /api/crons/{id}`` and the cron-folder routes, which
serialize their mutations under one loop-bound lock.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import re
import time
import uuid
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers.cron_shared import (
    _app_caller,
    _audit_app_cron,
    _cron_unreadable_response,
    _invalid_path_id_response,
    _redacted_grant_map,
    _refuse_foreign_app_job,
)
from kiro_crew.dashboard.handlers.source_providers import (  # noqa: F401 -- a handlers.cron public name
    is_owner_dashboard_request,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.usage_limit_cron_hold import usage_limit_wait
from kiro_crew.validation import MAX_SHORT_STRING

from ._shared import guard_owner_surface_routes, read_bounded_json

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")

#: How much of each job's ``last_result`` and ``last_error`` the list carries.
#: A row's tooltip and the partial-block phrase, which opens the error, need no
#: more, and a few hundred long results sent whole made the body megabytes. The
#: job dialog reads the whole text from ``GET /api/crons/{id}``.
_LIST_TEXT_PREVIEW = 1000

#: How long the list waits for a store another program holds before it answers busy.
_LIST_WAIT_SECS = 5.0


def _job_snapshot(job: Any) -> Any:
    """A copy of ``job`` the list build can read off the loop.

    Shallow, plus fresh containers for the fields that are lists or dicts and
    the schedule, which is the only nested object the build reads. Strings and
    numbers are immutable, so sharing them is safe.
    """
    snap = copy.copy(job)
    for name in ("skip_dates", "agent_sequence"):
        value = getattr(snap, name, None)
        if isinstance(value, list):
            setattr(snap, name, list(value))
    for name in ("secret_env", "secret_env_pending"):
        value = getattr(snap, name, None)
        if isinstance(value, dict):
            setattr(snap, name, dict(value))
    snap.schedule = copy.copy(job.schedule)
    return snap


async def api_crons(request: web.Request) -> web.Response:
    """``GET /api/crons``: every job, its last result and error cut to a preview."""
    return await _jobs_response(request, None)


async def api_cron_get(request: web.Request) -> web.Response:
    """``GET /api/crons/{id}``: one job's row, its last result and error whole."""
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.get")
    if app_denied is not None:
        return app_denied
    return await _jobs_response(request, job_id)


async def _jobs_response(request: web.Request, job_id: str | None) -> web.Response:
    # Function-local for the reason the helpers in cron_shared are: importing
    # `kiro_crew.apps.cron_sdk` executes `kiro_crew.apps.__init__`, which pulls
    # `bridges` and its documented mcp_cron cycle. Nothing on the boot path
    # needs this symbol, so paying for it per request keeps that cycle out of
    # module import order entirely.
    from kiro_crew.apps.cron_sdk import app_owner_name
    from kiro_crew.cron import (  # noqa: F811
        CronStoreUnreadable,
        _job_tz,
        compute_next_run_ts,
        default_timezone_name,
        effective_wake_budget,
        format_schedule,
        get_local_tz,
        job_zone_name,
    )
    from kiro_crew.cron_service.model import parked_by_its_run
    from kiro_crew.cron_service.schedule import backoff_delaying_next_run, never_fires
    from kiro_crew.dashboard.chat_utils_display import _redact_for_display
    from kiro_crew.host_timezone import published_host_timezone
    from kiro_crew.security.redaction_switch import always_scan, credential_pass_bypassed

    def _r(text: str) -> str:
        # The two redaction passes every free-text field below goes through.
        return redact_credentials(redact_exfiltration_urls(text)[0])[0]

    def _deny_allows(job: Any) -> list[dict[str, str]]:
        # The rule key goes back verbatim, as Remove sends it; the label is redacted.
        from kiro_crew.dashboard.cron_deny_allow import rule_label, verified_allows

        return [{"rule": k, "label": _r(rule_label(k))} for k in verified_allows(job)]

    def _deny_work(job: Any) -> str:
        from kiro_crew.dashboard.cron_deny_allow import work_digest

        return work_digest(job)

    def _result_text(text: str) -> str:
        # The credential pass over the whole text, through the display redaction's
        # cache: it keeps the answer under a keyed digest of the text and of every
        # setting the pass reads, so a list re-read redacts only the results it does
        # not hold. That pass opens the chat seam, which the owner's redaction setting
        # stands down; `_r` stands down only in a scope the caller opened, so outside
        # one the pass runs in full. The list carries the opening of the answer.
        with contextlib.nullcontext() if credential_pass_bypassed() else always_scan():
            text = _redact_for_display(text)
        return text if job_id is not None else text[:_LIST_TEXT_PREVIEW]

    state: DashboardState = request.app["state"]
    # Freshness-guaranteed list for the user-facing GET: offloads a locked
    # _sync() + snapshot to a worker thread so a cron just created by a separate
    # process (CLI / MCP) shows up immediately, without ever blocking the event
    # loop with the store read/hash. The hot per-connection status push and the
    # other mutation handlers keep using the cache-only list_jobs().
    jobs = await state.crons.list_jobs_async(include_disabled=True, wait_secs=_LIST_WAIT_SECS)
    # An unreadable store loads as an empty list; answer the write routes'
    # refusal so the page says so instead of showing no jobs. A missing
    # file is not unreadable and still lists as empty.
    try:
        state.crons.raise_if_store_unreadable()
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    # An app token reaches this list route, but like every per-job cron route
    # it sees only the jobs it created, judged by the same host-written
    # ``created_by`` ``app:<name>`` stamp ``_refuse_foreign_app_job`` reads.
    # Without this the dashboard's polling endpoint would hand an app every
    # job's ``message``, ``last_result``, ``last_error``, ``command`` and
    # ``script`` -- exactly the run data the per-job gates protect --
    # leaving the trust boundary open on the one route that returns it in bulk.
    # Filtered here so every field below is already scoped. The app-only branch
    # writes one SEL row recording the ownership scoping decision: token-auth
    # events log only authentication and dashboard GET auditing is excluded, so
    # this is the only record that the app was confined to its own jobs. The
    # row is written ONLY on the app path -- the owner, dashboard and
    # internal-secret callers (``app == ""``) skip the filter and the audit, so
    # the owner-view poll stays unaudited and unaffected, as before.
    app = _app_caller(request)
    if job_id is not None:
        # api_cron_get has already refused, and audited, a job this app does not own.
        jobs = [j for j in jobs if j.id == job_id]
    elif app:
        jobs = [j for j in jobs if app_owner_name(j.created_by) == app]
        _audit_app_cron(app, "crons.list", "allowed", f"jobs={len(jobs)}")
    # A crewmate's goal check-ins are controlled only by its Proactive switches,
    # so neither the Schedule page nor a crewmate's schedule list lists them;
    # the store still runs them. The stale-wake job is controlled only by its
    # Feature preview switch, so it is left out too. Only those: every other
    # managed job stays.
    from kiro_crew.dashboard.goal_reminder import is_reminder_job
    from kiro_crew.dashboard.stale_wake import is_stale_wake_job

    jobs = [j for j in jobs if not is_reminder_job(j) and not is_stale_wake_job(j)]
    if job_id is not None and not jobs:
        return web.json_response({"error": "job not found", "code": "job_not_found"}, status=404)
    now = time.time()
    tz_name, _ = get_local_tz()
    # What a job with no zone of its own follows, as the job form offers it: the
    # configured zone, or "local" when none is configured. And the zone "local"
    # resolves to right now, so the page can say where "local" is. Both are
    # snapshots: no config or host read on the loop.
    default_tz = default_timezone_name()
    host_tz = published_host_timezone()
    # Secret-grant metadata is owner-view only (see the field comment below).
    # This is a read-path CLASSIFICATION on the dashboard's polling endpoint,
    # deliberately NOT SEL-audited per decision: the panel refreshes every few
    # seconds, so a per-poll event would flood the log without adding signal,
    # and no secret VALUE is ever serialized here (names only). Every
    # privileged grant MUTATION (request, approve, deny, revoke, and both
    # denial branches) writes its own SEL event.
    # The secret grants are the vault's, which stays the machine owner's.
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    _owner_view = is_host_owner_dashboard_request(request)
    # The run claims and the slot registry belong to the loop, so they are read
    # here; everything else is built in a worker thread below. Building every
    # row (each free-text field through both redaction passes) and encoding the
    # body took hundreds of milliseconds on the loop for a few hundred jobs with
    # long results, and the Schedule page reads this list often.
    live = {}
    for j in jobs:
        running = state.crons.is_running(j.id)
        live[j.id] = (
            state.has_slot(f"cron-{j.id}"),
            running,
            state.crons.running_since(j.id),
            # Only a claimed run can be waiting out its jitter.
            state.crons.run_waiting_until(j.id) if running else None,
        )
    # Copies, taken on the loop: a run or a mutator may write a job's fields
    # (or fill one of its lists and dicts) while the worker reads them.
    jobs = [_job_snapshot(j) for j in jobs]

    def _build() -> str:
        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.config import live as live_config
        from kiro_crew.cron_service.auto_vouch import withheld_note
        from kiro_crew.cron_service.mcp_check import McpCheck, missing_mcp_servers
        from kiro_crew.cron_service.owner_grant import lends_normal_job_trust
        from kiro_crew.dashboard import crew_api_schedule_runs

        # Read only for a job a Bot made; unreadable lends nothing, as at a fire.
        config = None
        if any(j.owner_member_id for j in jobs):
            with contextlib.suppress(Exception):
                config = live_config.snapshot() or KiroCrewConfig.load()
        # One read of each MCP source for the whole list.
        mcp_check = McpCheck()
        data = [
            {
                "id": j.id,
                "name": _r(j.name),
                "message": _r(j.message),
                "enabled": j.enabled,
                "schedule": _r(format_schedule(j.schedule, tz_name=job_zone_name(j) or tz_name)),
                "cron_expr": j.schedule.cron_expr if j.schedule.kind == "cron" else None,
                "every_secs": j.schedule.every_secs if j.schedule.kind == "every" else None,
                # A one-shot's run time (epoch seconds): the page says a paused one
                # missed it, and keeps Run on for it.
                "at": j.schedule.at_ts if j.schedule.kind == "at" else None,
                "created_ts": j.created_ts or None,
                "last_status": j.last_status,
                # The installed app that owns this job, or None for a person-owned
                # one. Derived from `created_by` rather than serialized raw: that
                # field doubles as a human creator's Slack user ID, which this
                # endpoint has no reason to disclose, and the app reading is the
                # only one a consumer here wants. Host-written at creation, so an
                # app cannot claim another app's jobs by supplying it.
                "app": app_owner_name(j.created_by) or None,
                # A Crew API schedule: its run reads none of the chat, model, approval,
                # minimal-context or channel settings, so the job form leaves them out.
                "crew_api_schedule": crew_api_schedule_runs.is_schedule_job(j),
                # Whether the USER paused this job, as opposed to execution pausing
                # it after repeated failures. Both land as `enabled=False`, so
                # `enabled` alone cannot tell them apart -- and the difference is the
                # whole signal for a consumer judging health: a job the user paused
                # on purpose is not a health signal, while one auto-paused after
                # consecutive failures is the WORST one, which `unhealthy_jobs_from_disk`
                # already treats that way by skipping only user pauses.
                "user_paused": j.user_paused,
                # A fired one-shot is parked with the user-pause flags. This says
                # the park is its run's, so a failed one-shot stays a health signal.
                "parked_after_run": parked_by_its_run(
                    j.schedule.kind, j.user_paused, j.user_pause_requested, j.last_run_ts
                ),
                "agent": _r(j.agent_id or "") or None,
                "member_id": j.member_id or None,
                "memory_store": j.memory_store or None,
                # The crews a sequence job actually wakes. Serialized because
                # `agent_sequence` takes PRECEDENCE over `agent_id` at run time, so a
                # consumer reading only `agent` would attribute such a job to the
                # wrong crew (an empty `agent_id` reads as "the default crew").
                "agent_sequence": [_r(a or "") for a in (j.agent_sequence or [])],
                "model": _r(j.model or "") or None,
                "channel": _r(j.channel or "") or None,
                # The pinned destination on another channel; null when unpinned.
                "channel_type": _r(j.channel_type) or None,
                "target_id": _r(j.target_id) or None,
                # "" not null: the stored default, and a value PATCH accepts.
                "approval_mode": _r(j.approval_mode or ""),
                # On Normal the job still runs unasked: its Bot's Profile is on Trust.
                "bot_trust": lends_normal_job_trust(j, config),
                # A routine that works in apps: it is on Normal or on Trust, never on Reads.
                "works_in_apps": j.works_in_apps is True,
                # The chat session that owns this job. Ownership decides chat-side
                # reachability: cron_list only shows a session its own jobs, so a job
                # whose key is empty (None here) is invisible to every chat session
                # and manageable only from this page or the CLI. Raw value on
                # purpose — the frontend decides presentation, and a derived
                # "reachable" boolean would be a second encoding of the same fact.
                "session_key": _r(j.session_key or "") or None,
                "silent": j.silent,
                "strict_schedule": j.strict_schedule,
                "hide_in_chat": j.hide_in_chat,
                # Returned so the edit form can show the job's real setting instead
                # of defaulting the control to off and silently clearing the flag on
                # the next save.
                "minimal_context": j.minimal_context,
                # What the service enforces, not the raw field: a stored value
                # outside its range runs under the default instead.
                "timeout_secs": effective_wake_budget(j),
                # Same reason: without it a form control for the flag would default
                # to the store's True and a save would silently re-enable the
                # persistent session on a job the user set to ephemeral.
                "persistent_session": j.persistent_session,
                "new_chat_per_run": j.new_chat_per_run,
                # A reminder starts no session, so the form offers it no session switch.
                "notify_only": j.notify_only is True,
                # Same reason: the edit form's switch would read "resume" and a
                # save would turn a "fresh" job back.
                "on_tab_close": j.on_tab_close,
                # The edit form's auto-pause field reads it so a save shows the
                # job's real limit; 0 means the job never auto-pauses.
                "auto_pause_after_failures": j.auto_pause_after_failures,
                "alert_after_failures": j.alert_after_failures,
                "folder_id": j.folder_id,
                "chat_folder_id": j.chat_folder_id,
                # The Schedule-page template this job was seeded from, or None. A
                # stable catalog id (e.g. "error-digest"), not user free-text, so
                # it is returned as-is; the frontend matches it against the live
                # SCHEDULE_PRESETS to decide whether the source template moved.
                "source_preset": _r(j.source_preset or "") or None,
                # The template's prompt AS IT WAS at save time. The frontend
                # compares THIS against the live preset prompt (template moved?),
                # not the job's current message (which the user may have edited),
                # so the hint attributes the change to the template. Redacted with
                # the same pipeline as every other free-text field on this dict:
                # it is a client-settable POST field, so it cannot bypass the
                # dashboard's credential/exfiltration redaction. None when the job
                # carries no template lineage.
                "source_template_prompt": _r(j.source_template_prompt or "") or None,
                "last_run_ts": j.last_run_ts,
                "last_retry_count": j.last_retry_count,
                "last_retry_run_ts": j.last_retry_run_ts,
                "has_result": bool(j.last_result),
                "has_slot": live[j.id][0],
                "next_run_ts": compute_next_run_ts(j, now=now),
                # A cron expression that matches no calendar date (`0 0 31 2 *`):
                # saved as given, so the page says the job never runs.
                "never_runs": never_fires(j.schedule),
                # The MCP servers and sign-ins the job needs that its agent lacks
                # (cron_service/mcp_check), or None: the row names them. `code` is
                # one of mcp_check's fixed reason codes, which the page translates.
                "mcp_missing": [
                    {"server": _r(m.server), "reason": _r(m.reason), "code": m.code}
                    for m in missing_mcp_servers(j, mcp_check)
                ]
                or None,
                # Why `next_run_ts` may sit later than the schedule says: a job
                # that keeps failing with auto-pause off (or a raised limit) backs
                # off, and compute_next_run_ts already returns the shifted time.
                # The raw epoch, not a "backing off" boolean, so the page compares
                # it against its own clock and the note clears once it passes.
                "consecutive_failures": j.consecutive_failures,
                # Only when the backoff is what moved the next run: null for a
                # disabled job and for one whose next slot is later anyway.
                "failure_backoff_until": backoff_delaying_next_run(j, now=now),
                "timezone": _r(j.timezone or "") or None,
                # The IANA zone the scheduler reads the job's wall clock in right
                # now (UTC when a configured name cannot load), so a page in another
                # zone (a browser on a phone) never resolves "local" or an inherited
                # zone itself, and never gets a name the browser cannot format in.
                "effective_tz": _r(getattr(_job_tz(j), "key", "") or "UTC"),
                "skip_dates": ([_r(d) for d in j.skip_dates] if j.skip_dates else None),
                "script": _r(j.script or "") or None,
                "command": _r(j.command or "") or None,
                # Grant metadata only — env-var names and vault secret NAMES;
                # plaintext values never leave the vault. Owner-only even so: a
                # non-owner dashboard token (an allowed Slack user's !dashboard
                # session) must not learn which vault entries exist or approve
                # targets — the same boundary the grant endpoint enforces. Keys
                # AND values are scanned like every sibling field: the store is
                # agent-writable and the read path loads these dicts verbatim,
                # so a mapping planted directly in the store must not carry
                # credential- or exfil-URL-shaped content to the dashboard.
                "secret_env": (_redacted_grant_map(j.secret_env) if _owner_view else None),
                "secret_env_pending": (
                    _redacted_grant_map(j.secret_env_pending) if _owner_view else None
                ),
                "secret_env_pending_ts": (j.secret_env_pending_ts or None) if _owner_view else None,
                # The deny rules the owner allowed for this job, owner-only like the
                # grants: only a list whose pin verifies, so a planted one shows nothing.
                "deny_rule_allows": (_deny_allows(j) if _owner_view else None),
                # What an allow sends back: the version of the job the owner saw.
                "deny_rule_work": (_deny_work(j) if _owner_view else None),
                "last_result": _result_text(j.last_result or "") or None,
                # When `last_result` was produced (epoch), so a notification can
                # tell whether the job's result is still the one it carries.
                "last_result_ts": j.last_result_ts or None,
                "last_error": _result_text(withheld_note(j) or j.last_error or "") or None,
                # A change of the routine paused it, beside how its last run went.
                "routine_ended": j.routine_ended is True,
                "is_running": live[j.id][1],
                "running_since": live[j.id][2],
                # Epoch time a claimed run starts executing, while it waits out
                # its jitter: `is_running` is true and nothing has run yet.
                "waiting_until": live[j.id][3],
                # The last run met a spent usage limit (a wait, not a failure),
                # and the reset it still waits for, if ahead.
                "usage_limit_held": usage_limit_wait(j, now)[0],
                "usage_limit_held_until": usage_limit_wait(j, now)[1],
            }
            for j in jobs
        ]
        from kiro_crew.preflight import has_host_sign_in

        # Only an edition with a host sign-in holds a run for it, so only there
        # does a row carry the job's switch and whether its last run was held.
        # A reminder is delivered before the hold, so its row carries neither.
        # Held is the stored outcome alone, so the held run never reads as a
        # failure until the next run, whether the wait is turned off or the
        # person signs in again. Waiting is a held run whose wait is on while
        # the sign-in still reads expired: once the person signs in again the
        # row stops waiting at once, not at the next run. A probe with no
        # answer keeps it waiting, and one still running after
        # ``has_host_sign_in`` waited its bound is not waited for again, so a
        # listing pays that bound at most once. A schedule that never fires
        # is not waiting for anything, so Never runs wins over the wait. With
        # ``cron.sign_in_notice`` off the owner
        # chose not to hear of the wait, so a held run shows as the error it
        # is stored as, neither held nor waiting.
        host_sign_in = has_host_sign_in()
        if host_sign_in:
            from kiro_crew.config import KiroCrewConfig
            from kiro_crew.config import live as live_config
            from kiro_crew.preflight import host_sign_in_expired_now, host_sign_in_probe_pending

            notice = (live_config.snapshot() or KiroCrewConfig.load()).cron.sign_in_notice
            still_expired: bool | None = None
            probed = False
            for row, j in zip(data, jobs):
                if j.notify_only:
                    continue
                row["wait_for_host_sign_in"] = j.wait_for_host_sign_in is not False
                held = bool(
                    notice
                    and j.last_status == "error"
                    and j.last_error_kind == "host_sign_in_held"
                    and not j.script
                    and not j.command
                )
                waits = held and row["wait_for_host_sign_in"] and not row["never_runs"]
                if waits and not probed:
                    still_expired = (
                        None if host_sign_in_probe_pending() else host_sign_in_expired_now()
                    )
                    probed = True
                row["host_sign_in_held"] = held
                row["host_sign_in_waiting"] = waits and still_expired is not False
        if job_id is not None:
            return json.dumps(data[0])
        return json.dumps(
            {
                "jobs": data,
                "server_tz": _r(tz_name or "") or None,
                "default_tz": _r(default_tz),
                "host_tz": _r(host_tz) or None,
                "host_sign_in": host_sign_in,
            }
        )

    # The worker inherits this request's context, so a redaction scope the
    # caller is in applies there too.
    body = await asyncio.to_thread(_build)
    return web.Response(text=body, content_type="application/json")


# ── Cron Folders ──

# Serializes all cron-folder mutations (create/rename/delete) so concurrent
# requests cannot race on the in-memory list + disk persist cycle. The lock is
# created lazily and re-created if the running event loop changes (Python 3.10
# binds a Lock to the loop it first waits on) — loop-bound via the shared
# LoopBoundLock.
_cron_folders_lock = LoopBoundLock()


def _get_cron_folders_lock() -> LoopBoundLock:
    """Return the cron-folders lock (loop-bound; rebinds per running loop)."""
    return _cron_folders_lock


async def api_cron_folders(request: web.Request) -> web.Response:
    """GET /api/cron-folders — list all cron folders."""
    state: DashboardState = request.app["state"]
    if not getattr(state, "_cron_folders_authoritative", True):
        # A failed boot load left the list empty: re-read the file under the
        # writers' lock, as they do. A file that still cannot be read is served
        # as the list stands.
        async with _get_cron_folders_lock():
            with contextlib.suppress(OSError):
                await asyncio.to_thread(state._reload_cron_folders_if_unknown)
    # Serialize a shallow snapshot, not the live list: rename_cron_folder
    # mutates a folder dict's "name" in place, so encoding state._cron_folders
    # by reference could interleave with a concurrent rename and surface a torn
    # or stale name. Copying each dict gives the encoder a stable read. This
    # mirrors the chat-folders GET (api_chat_folders), which likewise does not
    # return the live list — it builds a fresh list off-thread.
    return web.json_response([dict(f) for f in state._cron_folders])


async def api_cron_folders_create(request: web.Request) -> web.Response:
    """POST /api/cron-folders — create a new cron folder."""
    state: DashboardState = request.app["state"]
    # Default cap: the body is a single short folder name.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    if not isinstance(body.get("name"), str):
        return web.json_response(
            {"error": "name must be a string", "code": "name_required"}, status=400
        )
    name = body["name"].strip()
    if not name:
        return web.json_response({"error": "name is required", "code": "name_required"}, status=400)
    if len(name) > MAX_SHORT_STRING:
        return web.json_response({"error": "name too long", "code": "name_too_long"}, status=400)

    async with _get_cron_folders_lock():
        folder_id = uuid.uuid4().hex[:8]
        try:
            folder = await asyncio.to_thread(state.create_cron_folder, name, folder_id)
        except Exception:
            logger.warning("Failed to persist cron folder create", exc_info=True)
            return web.json_response(
                {"error": "failed to save folder", "code": "folder_save_failed"}, status=500
            )
    state.push_refresh("crons")
    return web.json_response(folder)


# Folder ids are minted server-side as 8 hex characters. A missing reference of
# that shape is a stale id, never a name to create (the MCP tool's rule too).
_FOLDER_ID_SHAPE = re.compile(r"[0-9a-f]{8}")


async def create_or_adopt_cron_folder(state: DashboardState, name: str) -> tuple[str, str | None]:
    """Return the id of the folder called ``name``, creating it when there is none.

    The app cron bridge's create path. It runs under the same lock and writes the
    same in-memory list as ``POST /api/cron-folders``, so the dashboard's next
    wholesale save keeps the folder. The name is matched again under the lock,
    case-insensitively, so two registrations racing on one missing name make one
    folder. A name several folders share is refused, as the lookup refuses it.
    Returns ``(folder_id, error)``; on an error the id is ``""``.
    """
    name = str(name or "").strip()
    if not name or len(name) > MAX_SHORT_STRING:
        return "", "folder name is empty or too long"
    if _FOLDER_ID_SHAPE.fullmatch(name):
        return "", f"cron folder not found: {name!r} looks like a folder id"
    async with _get_cron_folders_lock():
        # A failed boot load leaves the in-memory list empty: re-read it before
        # matching, or a name already on disk would be created a second time.
        try:
            await asyncio.to_thread(state._reload_cron_folders_if_unknown)
        except Exception:
            logger.warning("Failed to read cron folders before adopt", exc_info=True)
            return "", "failed to save folder"
        matches = [f for f in state._cron_folders if f["name"].strip().lower() == name.lower()]
        if len(matches) > 1:
            return "", f"{len(matches)} cron folders are named {name!r}"
        if matches:
            return str(matches[0]["id"]), None
        try:
            folder = await asyncio.to_thread(state.create_cron_folder, name, uuid.uuid4().hex[:8])
        except Exception:
            logger.warning("Failed to persist cron folder create", exc_info=True)
            return "", "failed to save folder"
    state.push_refresh("crons")
    return str(folder["id"]), None


def wire_app_cron_folder_creator(state: DashboardState) -> None:
    """Let the app cron bridge create missing folders through this dashboard.

    Call only after ``state.load_cron_folders()``: before it the in-memory list is
    empty, and a create would save over the folders on disk. The gateway's own start
    never asks for one (``register_app_crons_with_service(create_folders=False)``).
    """

    async def _create(name: str) -> tuple[str, str | None]:
        return await create_or_adopt_cron_folder(state, name)

    state.crons.folder_creator = _create


async def api_cron_folders_update(request: web.Request) -> web.Response:
    """PATCH /api/cron-folders/{folder_id} — rename a cron folder."""
    state: DashboardState = request.app["state"]
    folder_id = request.match_info["folder_id"]
    if (_e := _invalid_path_id_response(folder_id, "folder_id")) is not None:
        return _e
    # Default cap: the body is a single short folder name.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    if not isinstance(body.get("name"), str):
        return web.json_response(
            {"error": "name must be a string", "code": "name_required"}, status=400
        )
    name = body["name"].strip()
    if not name:
        return web.json_response({"error": "name is required", "code": "name_required"}, status=400)
    if len(name) > MAX_SHORT_STRING:
        return web.json_response({"error": "name too long", "code": "name_too_long"}, status=400)

    async with _get_cron_folders_lock():
        try:
            folder = await asyncio.to_thread(state.rename_cron_folder, folder_id, name)
        except Exception:
            logger.warning("Failed to persist cron folder rename", exc_info=True)
            return web.json_response(
                {"error": "failed to save folder", "code": "folder_save_failed"}, status=500
            )
    if folder is None:
        return web.json_response(
            {"error": "folder not found", "code": "folder_not_found"}, status=404
        )
    state.push_refresh("crons")
    return web.json_response(folder)


async def api_cron_folders_delete(request: web.Request) -> web.Response:
    """DELETE /api/cron-folders/{folder_id} — delete folder and clear assignments."""
    state: DashboardState = request.app["state"]
    folder_id = request.match_info["folder_id"]
    if (_e := _invalid_path_id_response(folder_id, "folder_id")) is not None:
        return _e
    async with _get_cron_folders_lock():
        try:
            found = await asyncio.to_thread(state.delete_cron_folder, folder_id)
        except Exception:
            logger.warning("Failed to persist cron folder delete", exc_info=True)
            return web.json_response(
                {"error": "failed to save folder", "code": "folder_save_failed"}, status=500
            )
    if not found:
        return web.json_response(
            {"error": "folder not found", "code": "folder_not_found"}, status=404
        )
    state.push_refresh("crons")
    return web.json_response({"ok": True})


# Every api_* handler in this module is an owner surface, so a private member's
# internal call is refused before it runs, and so is a dashboard session that is
# neither the owner nor a teammate; an app token keeps its own job confinement.
guard_owner_surface_routes(globals(), member_scoped=frozenset(), dashboard_owner_only=True)
